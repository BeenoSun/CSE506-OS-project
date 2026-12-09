/* SPDX-License-Identifier: GPL-2.0-only */
#define _GNU_SOURCE
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include "agent_shared.h"
#include "controller.h"
#include "queue_depths.h"
#include "runtime_control.h"
#include "scx_agent.skel.h"

static volatile sig_atomic_t stop;

static void on_signal(int signo) { (void)signo; stop = 1; }
static __u64 now_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (__u64)ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}

static int libbpf_log(enum libbpf_print_level level, const char *fmt, va_list args)
{
	return level == LIBBPF_DEBUG ? 0 : vfprintf(stderr, fmt, args);
}

static void json_string(const char *text)
{
	putchar('"');
	for (const unsigned char *s = (const unsigned char *)text; *s; s++) {
		if (*s == '"' || *s == '\\') printf("\\%c", *s);
		else if (*s < 32) printf("\\u%04x", *s);
		else putchar(*s);
	}
	putchar('"');
}

struct policy_report {
	__u64 events[POLICY_REFRESH + 1];
	bool refined, queue_depths;
};

static int on_policy_event(void *context, void *data, size_t size)
{
	static const char *const kinds[] = {
		[POLICY_ACTIVATE] = "activate", [POLICY_ADMIT] = "admit",
		[POLICY_BUDGET] = "budget", [POLICY_EXPIRE] = "expire", [POLICY_EXIT] = "exit",
		[POLICY_REFRESH] = "refresh",
	};
	const struct policy_event *event = data;
	struct policy_report *report = context;
	if (size != sizeof(*event) || event->kind >= sizeof(kinds) / sizeof(kinds[0]) ||
	    !kinds[event->kind] || (event->kind == POLICY_REFRESH && !report->refined)) return -EINVAL;
	report->events[event->kind]++;
	printf("{\"type\":\"policy_event\",\"kind\":\"%s\",\"pid\":%u,\"tid\":%u,"
	       "\"window_id\":%llu,\"start_ticks\":%llu,\"activation_ns\":%llu,"
	       "\"ts_ns\":%llu,\"waking_ns\":%llu,\"enq_flags\":%llu,"
	       "\"candidate\":%u,\"ordinal\":%u",
	       kinds[event->kind], event->tgid, event->tid, event->window_id, event->start_ticks,
	       event->activation_ns, event->ts_ns, event->waking_ns, event->enq_flags,
	       event->candidate, event->ordinal);
	if (report->refined)
		printf(",\"revision\":%u,\"remaining_before\":%u,\"remaining_after\":%u,\"signal_ns\":%llu",
		       event->revision, event->remaining_before, event->remaining_after, event->signal_ns);
	puts("}");
	return 0;
}

/* Run only after detaching the producers and draining both rings. Periodic
 * per-CPU counter snapshots may split the increments from a single enqueue.
 */
static int check_policy_counts(const __u64 *totals, const struct policy_report *report)
{
	__u64 admissions = totals[STAT_POLICY_ADMISSIONS];
	__u64 accounted = totals[STAT_NORMAL_ENQUEUE] + totals[STAT_BOOST_REQUEST_READY] +
	                  totals[STAT_BOOST_RESPONSE_READY] + admissions;
	bool complete = totals[STAT_ENQUEUE] == accounted && !totals[STAT_POLICY_DROPPED] &&
	                report->events[POLICY_ACTIVATE] == totals[STAT_POLICY_ACTIVATIONS] &&
	                report->events[POLICY_ADMIT] == admissions &&
	                report->events[POLICY_BUDGET] == totals[STAT_POLICY_BUDGET] &&
	                report->events[POLICY_EXPIRE] == totals[STAT_POLICY_EXPIRED] &&
	                report->events[POLICY_EXIT] == totals[STAT_POLICY_EXIT] &&
	                report->events[POLICY_REFRESH] == totals[STAT_POLICY_REFRESHES] &&
	                !totals[STAT_POLICY_CONFLICTS];
	printf("{\"type\":\"policy_accounting\",\"enqueues\":%llu,\"accounted_enqueues\":%llu,"
	       "\"policy_admissions\":%llu,\"traced_admissions\":%llu,\"complete\":%s}\n",
	       totals[STAT_ENQUEUE], accounted, admissions, report->events[POLICY_ADMIT],
	       complete ? "true" : "false");
	return complete ? 0 : -1;
}

static int emit_stats(struct scx_agent *skel, int ncpu, __u64 *values,
                      const struct policy_report *report, bool final)
{
	__u64 totals[STAT_COUNT] = {0};
	__u32 output_count = STAT_POLICY_ACTIVATIONS;
	if (report)
		output_count = report->refined || report->queue_depths ? STAT_COUNT : STAT_POLICY_REFRESHES;
	const __u32 read_count = final && report ? STAT_COUNT : output_count;
	for (__u32 key = 0; key < read_count; key++) {
		if (bpf_map_lookup_elem(bpf_map__fd(skel->maps.stats), &key, values)) {
			fprintf(stderr, "read stats: %s\n", strerror(errno));
			return -1;
		}
		for (int cpu = 0; cpu < ncpu; cpu++) totals[key] += values[cpu];
	}
	printf("{\"type\":\"stats\",\"monotonic_ns\":%llu,\"stats\":{", now_ns());
	for (__u32 key = 0; key < output_count; key++)
		printf("%s\"%s\":%llu", key ? "," : "", agent_stat_names[key], totals[key]);
	puts("}}");
	return final && report ? check_policy_counts(totals, report) : 0;
}

static int open_socket(const char *path)
{
	struct sockaddr_un addr = { .sun_family = AF_UNIX };
	if (strlen(path) >= sizeof(addr.sun_path)) { errno = ENAMETOOLONG; return -1; }
	strcpy(addr.sun_path, path);
	int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
	if (fd < 0) return -1;
	int one = 1;
	if (setsockopt(fd, SOL_SOCKET, SO_PASSCRED, &one, sizeof(one)) ||
	    bind(fd, (struct sockaddr *)&addr, sizeof(addr))) {
		int error = errno; close(fd); errno = error; return -1;
	}
	return fd;
}

static int on_trace(void *context, void *data, size_t size)
{
    (void)context;
    if (size != sizeof(struct agent_trace)) return -EINVAL;
    const struct agent_trace *trace = data;
    const char *kind = trace->type == AGENT_TRACE_ENQUEUE ? "enqueue" :
                       trace->type == AGENT_TRACE_RUNNING ? "running" : NULL;
    const char *phase = trace->phase == AGENT_REQUEST_READY ? "REQUEST_READY" :
                        trace->phase == AGENT_RESPONSE_READY ? "RESPONSE_READY" : NULL;
    if (!kind || !phase) return -EINVAL;
    printf("{\"type\":\"trace\",\"kind\":\"%s\",\"pid\":%u,\"tid\":%u,"
           "\"event_id\":%llu,\"phase\":\"%s\",\"ts_ns\":%llu,"
           "\"boosted\":%s,\"enq_flags\":%llu}\n", kind, trace->tgid, trace->tid,
           trace->event_id, phase, trace->ts_ns, trace->boosted ? "true" : "false", trace->enq_flags);
    return 0;
}

struct kernel_symbol {
    __u64 address;
    char *name; /* NULL also records a non-text boundary for lookup */
};

struct symbol_table {
    struct kernel_symbol *symbols;
    size_t count;
    const char *status;
};

struct path_report {
    bool seen[AGENT_WAKE_STACK_ENTRIES];
    unsigned long long errors[4096], observed, captured, missing, invalid;
    const struct symbol_table *live_symbols; /* non-NULL only for prospective classification */
    int stack_fd, class_fd;
    unsigned int tcp_stacks, exit_pipe_stacks, other_stacks, lookup_failures, update_failures;
    unsigned long long tcp_candidates, exit_pipe_candidates;
};

static int compare_symbols(const void *lhs, const void *rhs)
{
    const struct kernel_symbol *a = lhs, *b = rhs;
    if (a->address != b->address) return a->address < b->address ? -1 : 1;
    if (!a->name || !b->name) return (a->name != NULL) - (b->name != NULL);
    return strcmp(a->name, b->name);
}

static bool permitted_symbol(const char *name)
{
    if ((!isalpha((unsigned char)*name) && *name != '_') ||
        !strncmp(name, "bpf_prog_", 9) || strlen(name) >= 256) return false;
    return strspn(name, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.$") == strlen(name);
}

static struct symbol_table load_symbols(void)
{
    struct symbol_table table = { .status = "unavailable" };
    FILE *file = fopen("/proc/kallsyms", "re");
    if (!file) return table;
    size_t capacity = 0, line_size = 0;
    char *line = NULL;
    table.status = "ok";
    while (getline(&line, &line_size, file) >= 0) {
        __u64 address;
        char type, name[512];
        if (sscanf(line, "%llx %c %511s", &address, &type, name) != 3 || !address) continue;
        if (table.count == capacity) {
            if (capacity >= (1U << 20)) { table.status = "symbol_limit"; break; }
            capacity = capacity ? capacity * 2 : 16384;
            void *more = reallocarray(table.symbols, capacity, sizeof(*table.symbols));
            if (!more) { table.status = "allocation_error"; break; }
            table.symbols = more;
        }
        char *saved_name = NULL;
        if (strchr("tTwW", type) && permitted_symbol(name)) {
            saved_name = strdup(name);
            if (!saved_name) { table.status = "allocation_error"; break; }
        }
        table.symbols[table.count++] = (struct kernel_symbol){address, saved_name};
    }
    if (ferror(file)) table.status = "read_error";
    else if (!table.count && !strcmp(table.status, "ok")) table.status = "hidden_or_empty";
    free(line);
    fclose(file);
    if (!strcmp(table.status, "ok"))
        qsort(table.symbols, table.count, sizeof(*table.symbols), compare_symbols);
    return table;
}

static const char *frame_symbol(const struct symbol_table *table, __u64 pc)
{
    if (strcmp(table->status, "ok")) return NULL;
    size_t lo = 0, hi = table->count;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (table->symbols[mid].address <= pc) lo = mid + 1;
        else hi = mid;
    }
    /* Do not carry an unrelated text symbol across a large layout gap or
     * beyond the last known symbol. Keep uncertain frames explicitly null.
     */
    if (!lo || (lo == table->count && table->symbols[lo - 1].address != pc) ||
        pc - table->symbols[lo - 1].address > 65536) return NULL;
    return table->symbols[lo - 1].name;
}

/* Compare the base name, allowing compiler clone suffixes such as .isra.0. */
static bool symbol_is(const char *symbol, const char *base)
{
    size_t len = strlen(base);
    return !strncmp(symbol, base, len) && (symbol[len] == '\0' || symbol[len] == '.');
}

static bool interrupt_root(const char *name)
{
    static const char *const roots[] = {
        "handle_softirqs", "__do_softirq", "do_softirq_own_stack", "common_interrupt",
        "__common_interrupt", "__irq_exit_rcu", "irq_exit_rcu",
    };
    for (size_t i = 0; i < sizeof(roots) / sizeof(roots[0]); i++)
        if (symbol_is(name, roots[i])) return true;
    return !strncmp(name, "asm_sysvec_", 11) || !strncmp(name, "asm_common_interrupt", 20) ||
           !strncmp(name, "asm_exc_", 8);
}

static __u32 classify_stack(const struct symbol_table *table, const __u64 *ips)
{
    bool epoll = false, readable = false, pipe = false;
    for (unsigned int i = 0; i < AGENT_WAKE_STACK_DEPTH && ips[i]; i++) {
        const char *name = frame_symbol(table, ips[i]);
        if (!name) {
            if (epoll) break; /* An unknown intervening frame may be an interrupt root. */
            continue;
        }
        if (interrupt_root(name)) break;
        if (readable && (symbol_is(name, "tcp_data_ready") || symbol_is(name, "tcp_data_queue")))
            return WAKE_CLASS_TCP_READABLE_EPOLL;
        if (pipe && symbol_is(name, "do_exit")) return WAKE_CLASS_EXIT_PIPE_EPOLL;
        if (epoll && symbol_is(name, "sock_def_readable")) readable = true;
        if (epoll && symbol_is(name, "pipe_release")) pipe = true;
        if (symbol_is(name, "ep_poll_callback")) epoll = true;
    }
    return WAKE_CLASS_OTHER;
}

/* Stack IDs are attachment-local, immutable (no BPF_F_REUSE_STACKID), and
 * initially unclassified. A publication can benefit only subsequent wakeups.
 */
static void learn_stack(struct path_report *report, __u32 id, __u64 first_seq)
{
    __u64 ips[AGENT_WAKE_STACK_DEPTH] = {0};
    if (bpf_map_lookup_elem(report->stack_fd, &id, ips)) {
        report->lookup_failures++;
        return;
    }
    __u32 class_id = classify_stack(report->live_symbols, ips);
    if (class_id == WAKE_CLASS_OTHER) { report->other_stacks++; return; }
    __u64 begin = now_ns();
    int error = bpf_map_update_elem(report->class_fd, &id, &class_id, BPF_EXIST);
    __u64 end = now_ns();
    if (error) { report->update_failures++; return; }
    if (class_id == WAKE_CLASS_TCP_READABLE_EPOLL) report->tcp_stacks++;
    else report->exit_pipe_stacks++;
    printf("{\"type\":\"wake_class_publication\",\"stack_id\":%u,\"class_id\":%u,"
           "\"first_seq\":%llu,\"update_begin_ns\":%llu,\"update_end_ns\":%llu}\n",
           id, class_id, first_seq, begin, end);
}

/* Capture-only runs defer all symbol resolution until after detach. */
static void emit_wake_paths(const struct path_report *report, const struct symbol_table *table)
{
    unsigned int referenced = 0, lookup_failures = 0, unresolved_total = 0, limited_total = 0;
    for (__u32 id = 0; id < AGENT_WAKE_STACK_ENTRIES; id++) {
        if (!report->seen[id]) continue;
        referenced++;
        __u64 ips[AGENT_WAKE_STACK_DEPTH] = {0};
        int lookup_errno = bpf_map_lookup_elem(report->stack_fd, &id, ips) ? errno : 0;
        if (lookup_errno) lookup_failures++;
        unsigned int depth = 0, unresolved = 0;
        printf("{\"type\":\"wake_stack\",\"stack_id\":%u,\"frames\":[", id);
        while (!lookup_errno && depth < AGENT_WAKE_STACK_DEPTH && ips[depth]) {
            const char *name = frame_symbol(table, ips[depth]);
            if (depth) putchar(',');
            if (name) json_string(name);
            else { fputs("null", stdout); unresolved++; }
            depth++;
        }
        bool limited = depth == AGENT_WAKE_STACK_DEPTH;
        printf("],\"unresolved_frames\":%u,\"depth_limited\":%s,\"lookup_errno\":%d}\n",
               unresolved, limited ? "true" : "false", lookup_errno);
        unresolved_total += unresolved;
        limited_total += limited;
    }
    printf("{\"type\":\"wake_path_summary\",\"stack_depth\":%u,\"stack_capacity\":%u,"
           "\"observed_enqueues\":%llu,\"captured_enqueues\":%llu,\"missing_context\":%llu,"
           "\"invalid_ids\":%llu,\"referenced_stacks\":%u,\"lookup_failures\":%u,"
           "\"unresolved_frames\":%u,\"depth_limited_stacks\":%u,\"symbol_status\":\"%s\","
           "\"capture_errors\":{", AGENT_WAKE_STACK_DEPTH, AGENT_WAKE_STACK_ENTRIES,
           report->observed, report->captured, report->missing, report->invalid,
           referenced, lookup_failures, unresolved_total, limited_total, table->status);
    bool first = true;
    for (unsigned int err = 1; err < 4096; err++) {
        if (!report->errors[err]) continue;
        printf("%s\"-%u\":%llu", first ? "" : ",", err, report->errors[err]);
        first = false;
    }
    puts("}}");
    if (report->live_symbols)
        printf("{\"type\":\"wake_classifier_summary\",\"tcp_stacks\":%u,\"exit_pipe_stacks\":%u,"
               "\"other_stacks\":%u,\"lookup_failures\":%u,\"update_failures\":%u,"
               "\"tcp_candidates\":%llu,\"exit_pipe_candidates\":%llu}\n",
               report->tcp_stacks, report->exit_pipe_stacks, report->other_stacks,
               report->lookup_failures, report->update_failures, report->tcp_candidates,
               report->exit_pipe_candidates);
}

static int on_runtime_trace(void *context, void *data, size_t size)
{
    struct path_report *paths = context;
    if (size != sizeof(struct runtime_trace)) return -EINVAL;
    const struct runtime_trace *t = data;
    const char *kind = t->type == RUNTIME_TRACE_ENQUEUE ? "enqueue" :
                       t->type == RUNTIME_TRACE_RUNNING ? "running" : NULL;
    if (!kind) return -EINVAL;
    bool learn = false;
    printf("{\"type\":\"runtime_trace\",\"kind\":\"%s\",\"window_id\":%llu,"
           "\"seq\":%llu,\"ts_ns\":%llu,\"waking_ns\":%llu,\"pid\":%u,\"tid\":%u,"
           "\"waker_pid\":%u,\"waker_tid\":%u,\"enq_flags\":%llu,\"boosted\":%s",
           kind, t->window_id, t->seq, t->ts_ns, t->waking_ns, t->tgid, t->tid,
           t->waker_tgid, t->waker_tid, t->enq_flags, t->boosted ? "true" : "false");
    if (paths) {
        int id = t->wake_stack_id;
        printf(",\"wake_stack_id\":%d,\"wake_stack_done_ns\":%llu,"
               "\"waker_start_ticks\":%llu,\"waker_target_depth\":%d",
               id, t->wake_stack_done_ns, t->waker_start_ticks, t->waker_target_depth);
        if (paths->live_symbols) printf(",\"wake_candidate\":%u", t->wake_candidate);
        if (t->type == RUNTIME_TRACE_ENQUEUE) {
            paths->observed++;
            if (paths->live_symbols) {
                paths->tcp_candidates += t->wake_candidate == WAKE_CANDIDATE_MODEL_TCP;
                paths->exit_pipe_candidates += t->wake_candidate == WAKE_CANDIDATE_HOOK_CONTINUATION;
            }
            if (id >= 0 && id < AGENT_WAKE_STACK_ENTRIES) {
                learn = paths->live_symbols && !paths->seen[id];
                paths->seen[id] = true;
                paths->captured++;
            } else if (id == AGENT_WAKE_STACK_NONE) paths->missing++;
            else if (id < 0 && id > -4096) paths->errors[-id]++;
            else paths->invalid++;
        }
    }
    puts("}");
    if (learn) learn_stack(paths, t->wake_stack_id, t->seq);
    return 0;
}

int main(int argc, char **argv)
{
	const char *path = NULL, *runtime_path = NULL, *policy_name = NULL;
	__u32 real_policy = REAL_POLICY_OFF;
	uid_t runtime_uid = (uid_t)-1;
	unsigned long duration = 30;
	bool boost = true, wake_paths = false, classify_wakes = false, queue_depths = false;
	bool replay_trace = false;
	const char *preferences = NULL, *budget_arg = NULL, *slice_arg = NULL;
	unsigned int budget = AGENT_REFINED_K;
	unsigned long long slice = AGENT_SLICE_NS;
	for (int i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--socket") && i + 1 < argc) path = argv[++i];
		else if (!strcmp(argv[i], "--runtime-socket") && i + 1 < argc) runtime_path = argv[++i];
        else if (!strcmp(argv[i], "--runtime-uid") && i + 1 < argc) {
            char *end; errno = 0; unsigned long value = strtoul(argv[++i], &end, 10);
            if (errno || !*argv[i] || *end || !value || value >= UINT_MAX) goto usage;
            runtime_uid = value;
        }
        else if (!strcmp(argv[i], "--duration") && i + 1 < argc) {
			char *end; errno = 0; duration = strtoul(argv[++i], &end, 10);
			if (errno || !*argv[i] || *end || duration < 1 || duration > 3600) goto usage;
		} else if (!strcmp(argv[i], "--no-boost")) boost = false;
		else if (!strcmp(argv[i], "--wake-paths")) wake_paths = true;
		else if (!strcmp(argv[i], "--classify-wakes")) classify_wakes = wake_paths = true;
		else if (!strcmp(argv[i], "--queue-depths")) queue_depths = true;
		else if (!strcmp(argv[i], "--replay-trace") && !replay_trace) replay_trace = true;
		else if (!strcmp(argv[i], "--preferences") && i + 1 < argc && !preferences) {
			preferences = argv[++i];
			if (strcmp(preferences, "both") && strcmp(preferences, "neither") &&
			    strcmp(preferences, "response") && strcmp(preferences, "request")) goto usage;
		} else if (!strcmp(argv[i], "--response-budget") && i + 1 < argc && !budget_arg) {
			budget_arg = argv[++i];
			if (strcmp(budget_arg, "1") && strcmp(budget_arg, "4") && strcmp(budget_arg, "8")) goto usage;
			budget = (unsigned int)(budget_arg[0] - '0');
		} else if (!strcmp(argv[i], "--slice-ms") && i + 1 < argc && !slice_arg) {
			slice_arg = argv[++i];
			if (strcmp(slice_arg, "1") && strcmp(slice_arg, "2") && strcmp(slice_arg, "4")) goto usage;
			slice = (unsigned int)(slice_arg[0] - '0') * 1000000ULL;
		}
		else if (!strcmp(argv[i], "--real-policy") && i + 1 < argc && !policy_name) {
			policy_name = argv[++i];
			if (!strcmp(policy_name, "off")) real_policy = REAL_POLICY_OFF;
			else if (!strcmp(policy_name, "single")) real_policy = REAL_POLICY_SINGLE;
			else if (!strcmp(policy_name, "process")) real_policy = REAL_POLICY_PROCESS;
			else if (!strcmp(policy_name, "refined")) real_policy = REAL_POLICY_REFINED;
			else goto usage;
			wake_paths = classify_wakes = true;
		}
		else goto usage;
	}
	if (!path || (!!runtime_path != (runtime_uid != (uid_t)-1)) || (wake_paths && !runtime_path) ||
	    (queue_depths && !policy_name) || (replay_trace && real_policy != REAL_POLICY_REFINED)) goto usage;
	if ((preferences || slice_arg || budget_arg) && (!policy_name ||
	    (real_policy != REAL_POLICY_OFF && real_policy != REAL_POLICY_REFINED))) goto usage;
	if (preferences && ((!strcmp(preferences, "neither")) != (real_policy == REAL_POLICY_OFF))) goto usage;
	if (real_policy == REAL_POLICY_OFF && budget != AGENT_REFINED_K) goto usage;
	bool response = real_policy == REAL_POLICY_REFINED &&
		(!preferences || !strcmp(preferences, "response") || !strcmp(preferences, "both"));
	bool request = real_policy == REAL_POLICY_REFINED &&
		(!preferences || !strcmp(preferences, "request") || !strcmp(preferences, "both"));
	umask(077);
	setvbuf(stdout, NULL, _IOLBF, 0);
	libbpf_set_print(libbpf_log);
	signal(SIGINT, on_signal); signal(SIGTERM, on_signal);
	int rc = 1, fd = -1, runtime_fd = -1, ncpu = libbpf_num_possible_cpus();
	struct bpf_link *link = NULL, *waking_link = NULL, *exit_link = NULL;
	int window_map_fd = -1, policy_map_fd = -1, epoch_map_fd = -1;
	struct policy_report counts = { .refined = real_policy == REAL_POLICY_REFINED, .queue_depths = queue_depths };
	struct policy_report *report = policy_name ? &counts : NULL;
	struct ring_buffer *ring = NULL, *runtime_ring = NULL;
	struct path_report *paths = wake_paths ? calloc(1, sizeof(*paths)) : NULL;
	struct symbol_table symbols = {0};
	__u64 *values = ncpu > 0 ? calloc(ncpu, sizeof(*values)) : NULL;
	struct scx_agent *skel = scx_agent__open();
	if (!skel || !values || (wake_paths && !paths)) { fprintf(stderr, "open/allocate failed\n"); goto out; }
	long hz = sysconf(_SC_CLK_TCK);
	if (hz <= 0 || 1000000000ULL % hz) { fprintf(stderr, "unsupported USER_HZ\n"); goto out; }
	skel->rodata->user_hz = hz;
	skel->rodata->boosts_enabled = boost;
	skel->rodata->capture_wake_stacks = wake_paths;
	skel->rodata->classify_wakes = classify_wakes;
	skel->rodata->real_policy = real_policy;
	skel->rodata->prefer_response = response;
	skel->rodata->prefer_request = request;
	skel->rodata->response_budget = budget;
	skel->rodata->slice_ns = slice;
	if (replay_trace) skel->rodata->runtime_event_limit = AGENT_REPLAY_MAX_EVENTS;
	skel->rodata->measure_queue_depths = queue_depths;
	if (!wake_paths && bpf_map__set_max_entries(skel->maps.wake_stacks, 1)) {
		fprintf(stderr, "configure inactive wake stack map failed\n"); goto out;
	}
	if (!classify_wakes && bpf_map__set_max_entries(skel->maps.wake_classes, 1)) {
		fprintf(stderr, "configure inactive wake class map failed\n"); goto out;
	}
	if (!report && bpf_map__set_max_entries(skel->maps.policy_epochs, 1)) {
		fprintf(stderr, "configure inactive policy epoch map failed\n"); goto out;
	}
	bpf_program__set_autoload(skel->progs.runtime_waking, runtime_path != NULL);
	bpf_program__set_autoload(skel->progs.policy_process_exit, real_policy != REAL_POLICY_OFF);
	if (scx_agent__load(skel)) { fprintf(stderr, "BPF load failed (root and host BPF access required)\n"); goto out; }
	if (paths) paths->stack_fd = bpf_map__fd(skel->maps.wake_stacks);
	if (classify_wakes) {
		symbols = load_symbols();
		paths->live_symbols = &symbols;
		paths->class_fd = bpf_map__fd(skel->maps.wake_classes);
	}
	ring = ring_buffer__new(bpf_map__fd(skel->maps.events), on_trace, NULL, NULL);
	if (!ring) { perror("trace ring buffer"); goto out; }
	if (report) {
		policy_map_fd = bpf_map__fd(skel->maps.preference_states);
		epoch_map_fd = bpf_map__fd(skel->maps.policy_epochs);
		if (ring_buffer__add(ring, bpf_map__fd(skel->maps.policy_events), on_policy_event, report)) {
			fprintf(stderr, "attach policy event ring failed\n"); goto out;
		}
	}
	if (real_policy != REAL_POLICY_OFF) {
		exit_link = bpf_program__attach(skel->progs.policy_process_exit);
		if (!exit_link) { perror("policy process exit tracepoint"); goto out; }
	}
	if (runtime_path) {
		window_map_fd = bpf_map__fd(skel->maps.runtime_windows);
        runtime_ring = ring_buffer__new(bpf_map__fd(skel->maps.runtime_events), on_runtime_trace, paths, NULL);
        if (!runtime_ring) { perror("runtime trace ring"); goto out; }
        waking_link = bpf_program__attach(skel->progs.runtime_waking);
        if (!waking_link) { perror("runtime waking tracepoint"); goto out; }
    }
    link = bpf_map__attach_struct_ops(skel->maps.agent_ops);
	if (!link) { fprintf(stderr, "attach failed: %s\n", strerror(errno)); goto out; }
	fd = open_socket(path);
	if (fd < 0) { perror("control socket"); goto out; }
    if (runtime_path) {
        runtime_fd = open_socket(runtime_path);
        if (runtime_fd < 0 || chown(runtime_path, runtime_uid, (gid_t)-1)) {
            perror("runtime control socket"); goto out;
        }
    }
	printf("{\"type\":\"attached\",\"protocol_version\":2,\"name\":\"agent_demo\",\"boosts_enabled\":%s,"
	       "\"partial\":true,\"slice_ns\":%llu,\"lease_ns\":%llu,\"cooldown_ns\":%llu%s%s",
	       boost ? "true" : "false", slice, AGENT_LEASE_NS, AGENT_COOLDOWN_NS,
	       wake_paths ? ",\"wake_paths\":true" : "", classify_wakes ? ",\"classify_wakes\":true" : "");
	if (report && report->refined)
		printf(",\"real_policy\":\"refined\",\"policy_response_budget\":%u,"
		       "\"policy_request_budget\":null,\"policy_expiry_ns\":%llu",
		       budget, (unsigned long long)AGENT_REFINED_TTL_NS);
	else if (report)
		printf(",\"real_policy\":\"%s\",\"policy_admission_limit\":%u,\"policy_expiry_ns\":%llu",
		       policy_name, real_policy == REAL_POLICY_SINGLE ? 1U :
		       real_policy == REAL_POLICY_PROCESS ? (unsigned int)AGENT_POLICY_MAX_ADMISSIONS : 0U,
		       (unsigned long long)AGENT_POLICY_TTL_NS);
	if (replay_trace) printf(",\"runtime_max_events\":%u", AGENT_REPLAY_MAX_EVENTS);
	if (preferences || slice_arg || budget_arg)
		printf(",\"prefer_response\":%s,\"prefer_request\":%s",
		       response ? "true" : "false", request ? "true" : "false");
	if (queue_depths) fputs(",\"queue_depths\":true", stdout);
	puts("}");
	__u64 deadline = now_ns() + duration * 1000000000ULL, next_stats = 0, next_reap = 0;
	rc = 0;
	while (!stop && !skel->bss->exit_kind && now_ns() < deadline) {
		if (now_ns() >= next_stats) {
			if (emit_stats(skel, ncpu, values, report, false)) { rc = 1; break; }
			next_stats = now_ns() + 1000000000ULL;
		}
		struct pollfd pfds[2] = {{ .fd = fd, .events = POLLIN },
                                 { .fd = runtime_fd, .events = POLLIN }};
        int ret = poll(pfds, runtime_fd >= 0 ? 2 : 1, runtime_fd >= 0 ? 20 : 100);
		if (ret < 0 && errno != EINTR) { perror("poll"); rc = 1; break; }
		if (ret > 0 && pfds[0].revents & POLLIN) controller_receive(bpf_map__fd(skel->maps.signals), fd);
		if (ret > 0 && pfds[1].revents & POLLIN)
			runtime_receive_policy(window_map_fd, policy_map_fd, epoch_map_fd, runtime_fd, runtime_uid);
		if (report && now_ns() >= next_reap) {
			runtime_policy_reap(window_map_fd, policy_map_fd);
			next_reap = now_ns() + 50000000ULL;
		}
        if (runtime_ring && ring_buffer__consume(runtime_ring) < 0) { rc = 1; break; }
        if (ring_buffer__consume(ring) < 0) { fprintf(stderr, "trace read failed\n"); rc = 1; break; }
	}
	/* A kernel-initiated exit before our teardown is an unsuccessful run. */
	if (skel->bss->exit_kind) rc = 1;
out:
	if (fd >= 0) { close(fd); unlink(path); }
	if (runtime_fd >= 0) { close(runtime_fd); unlink(runtime_path); }
	if (link) {
		bpf_link__destroy(link);
        bpf_link__destroy(waking_link); waking_link = NULL;
		bpf_link__destroy(exit_link); exit_link = NULL;
		if (report) runtime_policy_reap(window_map_fd, policy_map_fd);
        if (runtime_ring && ring_buffer__consume(runtime_ring) < 0) rc = 1;
		if (ring_buffer__consume(ring) < 0) rc = 1;
		if (emit_stats(skel, ncpu, values, report, true)) rc = 1;
		if (queue_depths && emit_queue_depths(bpf_map__fd(skel->maps.queue_depth_hist), ncpu)) rc = 1;
		if (paths) {
			if (!classify_wakes) symbols = load_symbols();
			emit_wake_paths(paths, &symbols);
		}
		printf("{\"type\":\"detached\",\"normal\":%s,\"exit_kind\":%u,\"exit_code\":%lld,\"exit_reason\":",
		       rc ? "false" : "true", skel->bss->exit_kind, skel->bss->exit_code);
		json_string(skel->bss->exit_reason); puts("}");
	}
	bpf_link__destroy(waking_link);
	bpf_link__destroy(exit_link);
	ring_buffer__free(runtime_ring);
	ring_buffer__free(ring);
	scx_agent__destroy(skel);
	for (size_t i = 0; i < symbols.count; i++) free(symbols.symbols[i].name);
	free(symbols.symbols);
	free(values);
	free(paths);
	return rc;
usage:
	fprintf(stderr, "Usage: %s --socket PATH [--duration 1..3600] [--no-boost] [--runtime-socket PATH --runtime-uid UID [--wake-paths | --classify-wakes | --real-policy off|single|process|refined [--preferences neither|response|request|both] [--response-budget 1|4|8] [--slice-ms 1|2|4] [--queue-depths] [--replay-trace (refined only)]]]\n", argv[0]);
	return 2;
}
