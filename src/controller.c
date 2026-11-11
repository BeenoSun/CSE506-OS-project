/* SPDX-License-Identifier: GPL-2.0-only */
#define _GNU_SOURCE
#include <bpf/bpf.h>
#include <errno.h>
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include "agent_shared.h"
#include "controller.h"

/* A producer may register only its own direct child. Both identities are
 * checked again on publication; helper PIDs are never used as target PIDs.
 * This trusted same-UID demo protocol is not a general delegated-access API.
 */
static struct registration {
	__u32 pid, owner;
	__u64 start_ticks, owner_ticks, last_grant;
} registrations[AGENT_MAX_SIGNALS];
static __u64 next_event_id;

static __u64 now_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (__u64)ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}

static int process_info(__u32 pid, __u64 *start, __u32 *parent)
{
	char path[64], buf[4096], *tail, *save = NULL, *word;
	snprintf(path, sizeof(path), "/proc/%u/stat", pid);
	FILE *f = fopen(path, "r");
	if (!f) return -1;
	if (!fgets(buf, sizeof(buf), f)) { fclose(f); return -1; }
	fclose(f);
	tail = strrchr(buf, ')');
	if (!tail) return -1;
	word = strtok_r(tail + 1, " ", &save);
	for (int field = 3; word; field++, word = strtok_r(NULL, " ", &save)) {
		if (field == 4 || field == 22) {
			char *end;
			errno = 0;
			__u64 value = strtoull(word, &end, 10);
			if (errno || end == word || *end) return -1;
			if (field == 4 && parent) *parent = value;
			if (field == 22) { *start = value; return 0; }
		}
	}
	return -1;
}

static struct registration *find_registration(__u32 pid)
{
	for (int i = 0; i < AGENT_MAX_SIGNALS; i++)
		if (registrations[i].pid == pid) return &registrations[i];
	return NULL;
}

static struct registration *allocate_registration(int map_fd)
{
	for (int i = 0; i < AGENT_MAX_SIGNALS; i++) {
		struct registration *r = &registrations[i];
		if (!r->pid) return r;
	}
	for (int i = 0; i < AGENT_MAX_SIGNALS; i++) {
		struct registration *r = &registrations[i];
		__u64 ticks;
		if (process_info(r->pid, &ticks, NULL) || ticks != r->start_ticks) {
			bpf_map_delete_elem(map_fd, &r->pid);
			memset(r, 0, sizeof(*r));
			return r;
		}
	}
	return NULL;
}

void controller_receive(int map_fd, int fd)
{
	char data[80], control[CMSG_SPACE(sizeof(struct ucred))], reply[160];
	struct sockaddr_un peer = {0};
	struct iovec iov = { .iov_base = data, .iov_len = sizeof(data) - 1 };
	struct msghdr msg = { .msg_name = &peer, .msg_namelen = sizeof(peer),
		.msg_iov = &iov, .msg_iovlen = 1,
		.msg_control = control, .msg_controllen = sizeof(control) };
	ssize_t n = recvmsg(fd, &msg, 0);
	if (n < 0) return;
	const char *status = "ERR invalid event", *phase_name = "INVALID";
	struct ucred *cred = NULL;
	__u32 phase = 0, pid = 0, owner = 0;
	struct agent_signal event = {0};
	__u64 committed = 0;
	for (struct cmsghdr *c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c)) {
		if (c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_CREDENTIALS &&
		    c->cmsg_len >= CMSG_LEN(sizeof(struct ucred))) cred = (void *)CMSG_DATA(c);
	}
	if (!cred || cred->uid != geteuid() || msg.msg_flags & (MSG_TRUNC | MSG_CTRUNC))
		goto answer;
	owner = cred->pid;
	data[n] = 0;
	if (memchr(data, 0, n)) goto answer;
	char *number = strchr(data, ' '), *end;
	if (!number || number == data || !number[1]) goto answer;
	*number++ = 0;
	for (const char *p = number; *p; p++)
		if (*p < '0' || *p > '9') goto answer;
	errno = 0;
	unsigned long parsed = strtoul(number, &end, 10);
	if (errno || *end || !parsed || parsed > INT_MAX) goto answer;
	pid = parsed;
	if (!strcmp(data, "REQUEST_READY")) { phase = AGENT_REQUEST_READY; phase_name = "REQUEST_READY"; }
	else if (!strcmp(data, "RESPONSE_READY")) { phase = AGENT_RESPONSE_READY; phase_name = "RESPONSE_READY"; }
	else if (!strcmp(data, "REGISTER")) phase_name = "REGISTER";
	else if (!strcmp(data, "CLEAR")) phase_name = "CLEAR";
	else if (!strcmp(data, "LOCAL") || !strcmp(data, "RETURN") || !strcmp(data, "WAIT")) {
		phase_name = !strcmp(data, "LOCAL") ? "LOCAL" : !strcmp(data, "RETURN") ? "RETURN" : "WAIT";
		status = "ERR unsupported event";
		goto answer;
	} else goto answer;
	struct registration *r = find_registration(pid);
	__u64 target_ticks, owner_ticks;
	__u32 parent;
	if (process_info(pid, &target_ticks, &parent) || process_info(owner, &owner_ticks, NULL)) {
		status = "ERR process identity"; goto answer;
	}
	if (!strcmp(phase_name, "REGISTER")) {
		if (parent != owner) { status = "ERR not direct parent"; goto answer; }
		if (!r) r = allocate_registration(map_fd);
		if (!r) { status = "ERR registrations full"; goto answer; }
		if (r->pid != pid || r->start_ticks != target_ticks ||
		    r->owner != owner || r->owner_ticks != owner_ticks) {
			bpf_map_delete_elem(map_fd, &pid);
			*r = (struct registration){ .pid = pid, .owner = owner,
				.start_ticks = target_ticks, .owner_ticks = owner_ticks };
		}
		status = "OK"; goto answer;
	}
	if (!r || r->owner != owner || r->owner_ticks != owner_ticks ||
	    r->start_ticks != target_ticks || parent != owner) {
		status = "ERR registration owner"; goto answer;
	}
	if (!strcmp(phase_name, "CLEAR")) {
		if (bpf_map_delete_elem(map_fd, &pid) && errno != ENOENT) {
			status = "ERR map delete"; goto answer;
		}
		/* Retain identity and cooldown; clearing cannot reset the quota. */
		status = "OK"; goto answer;
	}
	event.published_ns = now_ns();
	if (event.published_ns - r->last_grant < AGENT_COOLDOWN_NS) {
		/* Conservative rejection also revokes any unconsumed old lease. */
		bpf_map_delete_elem(map_fd, &pid);
		event.published_ns = 0;
		status = "THROTTLED"; goto answer;
	}
	event.event_id = ++next_event_id;
	event.phase = phase;
	event.start_ticks = target_ticks;
	event.credit = 1;
	event.deadline_ns = event.published_ns + AGENT_LEASE_NS;
	if (bpf_map_update_elem(map_fd, &pid, &event, BPF_ANY)) {
		status = "ERR map update"; goto answer;
	}
	committed = now_ns();
	r->last_grant = event.published_ns;
	status = "OK";
answer:
	if (committed)
		snprintf(reply, sizeof(reply), "OK %llu %llu %llu %llu", event.event_id,
			 event.published_ns, committed, event.deadline_ns);
	else
		snprintf(reply, sizeof(reply), "%s", status);
	if (msg.msg_namelen > sizeof(sa_family_t))
		sendto(fd, reply, strlen(reply), MSG_NOSIGNAL, (struct sockaddr *)&peer, msg.msg_namelen);
	printf("{\"type\":\"event\",\"pid\":%u,\"owner_pid\":%u,\"phase\":\"%s\","
	       "\"result\":\"%s\",\"event_id\":%llu,\"published_ns\":%llu,"
	       "\"committed_ns\":%llu,\"deadline_ns\":%llu,\"start_ticks\":%llu}\n",
	       pid, owner, phase_name, status, event.event_id, event.published_ns,
	       committed, event.deadline_ns, event.start_ticks);
}
