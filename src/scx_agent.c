/* SPDX-License-Identifier: GPL-2.0-only */
#define _GNU_SOURCE
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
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

static int emit_stats(struct scx_agent *skel, int ncpu, __u64 *values)
{
	__u64 totals[STAT_COUNT] = {0};
	for (__u32 key = 0; key < STAT_COUNT; key++) {
		if (bpf_map_lookup_elem(bpf_map__fd(skel->maps.stats), &key, values)) {
			fprintf(stderr, "read stats: %s\n", strerror(errno));
			return -1;
		}
		for (int cpu = 0; cpu < ncpu; cpu++) totals[key] += values[cpu];
	}
	printf("{\"type\":\"stats\",\"monotonic_ns\":%llu,\"stats\":{", now_ns());
	for (__u32 key = 0; key < STAT_COUNT; key++)
		printf("%s\"%s\":%llu", key ? "," : "", agent_stat_names[key], totals[key]);
	puts("}}");
	return 0;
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

int main(int argc, char **argv)
{
	const char *path = NULL;
	unsigned long duration = 30;
	bool boost = true;
	for (int i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--socket") && i + 1 < argc) path = argv[++i];
		else if (!strcmp(argv[i], "--duration") && i + 1 < argc) {
			char *end; errno = 0; duration = strtoul(argv[++i], &end, 10);
			if (errno || !*argv[i] || *end || duration < 1 || duration > 3600) goto usage;
		} else if (!strcmp(argv[i], "--no-boost")) boost = false;
		else goto usage;
	}
	if (!path) goto usage;
	umask(077);
	setvbuf(stdout, NULL, _IOLBF, 0);
	libbpf_set_print(libbpf_log);
	signal(SIGINT, on_signal); signal(SIGTERM, on_signal);
	int rc = 1, fd = -1, ncpu = libbpf_num_possible_cpus();
	struct bpf_link *link = NULL;
	struct ring_buffer *ring = NULL;
	__u64 *values = ncpu > 0 ? calloc(ncpu, sizeof(*values)) : NULL;
	struct scx_agent *skel = scx_agent__open();
	if (!skel || !values) { fprintf(stderr, "open/allocate failed\n"); goto out; }
	long hz = sysconf(_SC_CLK_TCK);
	if (hz <= 0 || 1000000000ULL % hz) { fprintf(stderr, "unsupported USER_HZ\n"); goto out; }
	skel->rodata->user_hz = hz;
	skel->rodata->boosts_enabled = boost;
	if (scx_agent__load(skel)) { fprintf(stderr, "BPF load failed (root and host BPF access required)\n"); goto out; }
	ring = ring_buffer__new(bpf_map__fd(skel->maps.events), on_trace, NULL, NULL);
	if (!ring) { perror("trace ring buffer"); goto out; }
	link = bpf_map__attach_struct_ops(skel->maps.agent_ops);
	if (!link) { fprintf(stderr, "attach failed: %s\n", strerror(errno)); goto out; }
	fd = open_socket(path);
	if (fd < 0) { perror("control socket"); goto out; }
	printf("{\"type\":\"attached\",\"protocol_version\":2,\"name\":\"agent_demo\",\"boosts_enabled\":%s,"
	       "\"partial\":true,\"slice_ns\":%llu,\"lease_ns\":%llu,\"cooldown_ns\":%llu}\n",
	       boost ? "true" : "false", (unsigned long long)AGENT_SLICE_NS, AGENT_LEASE_NS, AGENT_COOLDOWN_NS);
	__u64 deadline = now_ns() + duration * 1000000000ULL, next_stats = 0;
	rc = 0;
	while (!stop && !skel->bss->exit_kind && now_ns() < deadline) {
		if (now_ns() >= next_stats) {
			if (emit_stats(skel, ncpu, values)) { rc = 1; break; }
			next_stats = now_ns() + 1000000000ULL;
		}
		struct pollfd pfd = { .fd = fd, .events = POLLIN };
		int ret = poll(&pfd, 1, 100);
		if (ret < 0 && errno != EINTR) { perror("poll"); rc = 1; break; }
		if (ret > 0 && pfd.revents & POLLIN) controller_receive(bpf_map__fd(skel->maps.signals), fd);
		if (ring_buffer__consume(ring) < 0) { fprintf(stderr, "trace read failed\n"); rc = 1; break; }
	}
	/* A kernel-initiated exit before our teardown is an unsuccessful run. */
	if (skel->bss->exit_kind) rc = 1;
out:
	if (fd >= 0) { close(fd); unlink(path); }
	if (link) {
		bpf_link__destroy(link);
		if (ring_buffer__consume(ring) < 0) rc = 1;
		if (emit_stats(skel, ncpu, values)) rc = 1;
		printf("{\"type\":\"detached\",\"normal\":%s,\"exit_kind\":%u,\"exit_code\":%lld,\"exit_reason\":",
		       rc ? "false" : "true", skel->bss->exit_kind, skel->bss->exit_code);
		json_string(skel->bss->exit_reason); puts("}");
	}
	ring_buffer__free(ring);
	scx_agent__destroy(skel);
	free(values);
	return rc;
usage:
	fprintf(stderr, "Usage: %s --socket PATH [--duration 1..3600] [--no-boost]\n", argv[0]);
	return 2;
}
