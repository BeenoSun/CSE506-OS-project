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
#include "scx_agent.skel.h"

#define LEASE_NS 50000000ULL
#define COOLDOWN_NS 100000000ULL
static volatile sig_atomic_t stop;
static struct { pid_t pid; __u64 start_ticks, last_grant; } rates[AGENT_MAX_SIGNALS];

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

/* /proc/<tgid>/stat field 22, after the potentially space-containing comm. */
static int process_start(pid_t pid, __u64 *start)
{
	char path[64], buf[4096], *tail, *save = NULL, *word;
	snprintf(path, sizeof(path), "/proc/%d/stat", pid);
	FILE *f = fopen(path, "r");
	if (!f) return -1;
	if (!fgets(buf, sizeof(buf), f)) { fclose(f); return -1; }
	fclose(f);
	tail = strrchr(buf, ')');
	if (!tail) return -1;
	word = strtok_r(tail + 1, " ", &save);
	for (int field = 3; word; field++, word = strtok_r(NULL, " ", &save)) {
		if (field == 22) {
			char *end;
			errno = 0;
			*start = strtoull(word, &end, 10);
			return errno || end == word || *end ? -1 : 0;
		}
	}
	return -1;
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

static void receive_event(struct scx_agent *skel, int fd)
{
	char data[32], control[CMSG_SPACE(sizeof(struct ucred))];
	struct sockaddr_un peer = {0};
	struct iovec iov = { .iov_base = data, .iov_len = sizeof(data) - 1 };
	struct msghdr msg = { .msg_name = &peer, .msg_namelen = sizeof(peer),
		.msg_iov = &iov, .msg_iovlen = 1,
		.msg_control = control, .msg_controllen = sizeof(control) };
	ssize_t n = recvmsg(fd, &msg, 0);
	if (n < 0) return;
	const char *reply = "ERR invalid event", *phase_name = "INVALID";
	struct ucred *cred = NULL;
	__u32 phase = 0, pid = 0;
	for (struct cmsghdr *c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c)) {
		if (c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_CREDENTIALS &&
		    c->cmsg_len >= CMSG_LEN(sizeof(struct ucred))) cred = (void *)CMSG_DATA(c);
	}
	if (!cred || cred->uid != geteuid() || msg.msg_flags & (MSG_TRUNC | MSG_CTRUNC))
		goto answer;
	pid = cred->pid;
	data[n] = 0;
	if (memchr(data, 0, n)) goto answer;
	if (!strcmp(data, "LOCAL")) { phase = AGENT_LOCAL; phase_name = "LOCAL"; }
	else if (!strcmp(data, "WAIT")) { phase = AGENT_WAIT; phase_name = "WAIT"; }
	else if (!strcmp(data, "RETURN")) { phase = AGENT_RETURN; phase_name = "RETURN"; }
	else if (!strcmp(data, "CLEAR")) {
		phase_name = "CLEAR";
		if (bpf_map_delete_elem(bpf_map__fd(skel->maps.signals), &pid) && errno != ENOENT) {
			reply = "ERR map delete"; goto answer;
		}
		/* Keep cooldown identity: CLEAR must not enable immediate regrant. */
		reply = "OK"; goto answer;
	} else goto answer;
	struct agent_signal event = { .phase = phase };
	if (process_start(pid, &event.start_ticks)) { reply = "ERR process identity"; goto answer; }
	__u64 now = now_ns();
	int slot = -1;
	for (int i = 0; i < AGENT_MAX_SIGNALS; i++) {
		if (rates[i].pid == (pid_t)pid) { slot = i; break; }
		if (!rates[i].pid && slot == -1) slot = i;
	}
	if (slot < 0) {
		/* Reclaim dead/reused identities only when capacity is needed. */
		for (int i = 0; i < AGENT_MAX_SIGNALS; i++) {
			__u64 start;
			if (process_start(rates[i].pid, &start) || start != rates[i].start_ticks) {
				__u32 old_pid = rates[i].pid;
				bpf_map_delete_elem(bpf_map__fd(skel->maps.signals), &old_pid);
				rates[i].pid = 0;
				slot = i;
				break;
			}
		}
	}
	if (slot < 0) { reply = "ERR registrations full"; goto answer; }
	if (rates[slot].pid != (pid_t)pid || rates[slot].start_ticks != event.start_ticks) {
		rates[slot].pid = pid;
		rates[slot].start_ticks = event.start_ticks;
		rates[slot].last_grant = 0;
	}
	bool grant = phase != AGENT_WAIT && now - rates[slot].last_grant >= COOLDOWN_NS;
	event.deadline_ns = now + LEASE_NS;
	event.credit = grant;
	if (bpf_map_update_elem(bpf_map__fd(skel->maps.signals), &pid, &event, BPF_ANY)) {
		reply = "ERR map update"; goto answer;
	}
	if (grant) rates[slot].last_grant = now;
	reply = phase == AGENT_WAIT || grant ? "OK" : "THROTTLED";
answer:
	if (msg.msg_namelen > sizeof(sa_family_t))
		sendto(fd, reply, strlen(reply), MSG_NOSIGNAL, (struct sockaddr *)&peer, msg.msg_namelen);
	printf("{\"type\":\"event\",\"pid\":%u,\"phase\":\"%s\",\"result\":\"%s\"}\n",
	       pid, phase_name, reply);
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
	__u64 *values = ncpu > 0 ? calloc(ncpu, sizeof(*values)) : NULL;
	struct scx_agent *skel = scx_agent__open();
	if (!skel || !values) { fprintf(stderr, "open/allocate failed\n"); goto out; }
	long hz = sysconf(_SC_CLK_TCK);
	if (hz <= 0 || 1000000000ULL % hz) { fprintf(stderr, "unsupported USER_HZ\n"); goto out; }
	skel->rodata->user_hz = hz;
	skel->rodata->boosts_enabled = boost;
	if (scx_agent__load(skel)) { fprintf(stderr, "BPF load failed (root and host BPF access required)\n"); goto out; }
	link = bpf_map__attach_struct_ops(skel->maps.agent_ops);
	if (!link) { fprintf(stderr, "attach failed: %s\n", strerror(errno)); goto out; }
	fd = open_socket(path);
	if (fd < 0) { perror("control socket"); goto out; }
	printf("{\"type\":\"attached\",\"name\":\"agent_demo\",\"boosts_enabled\":%s,"
	       "\"partial\":true,\"slice_ns\":%llu,\"lease_ns\":%llu,\"cooldown_ns\":%llu}\n",
	       boost ? "true" : "false", (unsigned long long)AGENT_SLICE_NS, LEASE_NS, COOLDOWN_NS);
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
		if (ret > 0 && pfd.revents & POLLIN) receive_event(skel, fd);
	}
	/* A kernel-initiated exit before our teardown is an unsuccessful run. */
	if (skel->bss->exit_kind) rc = 1;
out:
	if (fd >= 0) { close(fd); unlink(path); }
	if (link) {
		bpf_link__destroy(link);
		if (emit_stats(skel, ncpu, values)) rc = 1;
		printf("{\"type\":\"detached\",\"normal\":%s,\"exit_kind\":%u,\"exit_code\":%lld,\"exit_reason\":",
		       rc ? "false" : "true", skel->bss->exit_kind, skel->bss->exit_code);
		json_string(skel->bss->exit_reason); puts("}");
	}
	scx_agent__destroy(skel);
	free(values);
	return rc;
usage:
	fprintf(stderr, "Usage: %s --socket PATH [--duration 1..3600] [--no-boost]\n", argv[0]);
	return 2;
}
