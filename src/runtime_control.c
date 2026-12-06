/* SPDX-License-Identifier: GPL-2.0-only */
#define _GNU_SOURCE
#include <bpf/bpf.h>
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include "agent_shared.h"
#include "runtime_control.h"

enum boundary { PRE_MODEL = 1, PRE_TOOL, MODEL_OK, TOOL_OK, ABANDON, STOP };
static const char *const boundaries[] = {
	[PRE_MODEL] = "pre_model", [PRE_TOOL] = "pre_tool", [MODEL_OK] = "model_ok",
	[TOOL_OK] = "tool_ok", [ABANDON] = "abandon", [STOP] = "stop"
};

/* WATCH is issued by the root parent. All hooks are authenticated descendants.
 * Trace windows and generation-limited scheduling state have different lifetimes. */
static struct watched {
	__u32 pid;
	__u64 start_ticks, window_id;
	char request_key[65];
	int active, orphan_gate;
	int pidfd;
	__u32 pending, opening_phase, opening_pid;
	__u64 opening_ticks, last_entry, sequence, generation;
	char pending_key[65];
} watched[16];
static __u64 next_window;

static __u64 now_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (__u64)ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}

static int identity(__u32 pid, __u64 *ticks, __u32 *parent, uid_t *uid)
{
	char path[64], data[4096], *tail, *save = NULL, *part;
	struct stat info;
	snprintf(path, sizeof(path), "/proc/%u", pid);
	if (stat(path, &info)) return -1;
	*uid = info.st_uid;
	snprintf(path, sizeof(path), "/proc/%u/stat", pid);
	FILE *file = fopen(path, "r");
	if (!file) return -1;
	if (!fgets(data, sizeof(data), file)) { fclose(file); return -1; }
	fclose(file);
	tail = strrchr(data, ')');
	if (!tail) return -1;
	part = strtok_r(tail + 1, " ", &save);
	for (int field = 3; part; field++, part = strtok_r(NULL, " ", &save)) {
		if (field == 4) *parent = strtoul(part, NULL, 10);
		if (field == 22) { *ticks = strtoull(part, NULL, 10); return 0; }
	}
	return -1;
}

static int is_descendant(__u32 child, const struct watched *target, uid_t uid, __u64 *sender_ticks)
{
	for (int depth = 0; depth < 16 && child > 1; depth++) {
		__u32 parent;
		__u64 ticks;
		uid_t owner;
		if (identity(child, &ticks, &parent, &owner) || owner != uid) return 0;
		if (depth == 0) *sender_ticks = ticks;
		if (child == target->pid) return ticks == target->start_ticks;
		if (parent == child) break;
		child = parent;
	}
	return 0;
}

static int positive_number(const char *token, __u64 limit, __u64 *result)
{
	if (!token || !*token || token[strspn(token, "0123456789")]) return -1;
	errno = 0;
	__u64 number = strtoull(token, NULL, 10);
	if (errno || !number || number > limit) return -1;
	*result = number;
	return 0;
}

static int parse_marker(char *data, const char **action, __u32 *target,
			char key[65], __u64 *entry, __u32 *phase)
{
	const char *space = " \t\r\n";
	char *save = NULL;
	char *command = strtok_r(data, space, &save);
	char *pid_text = strtok_r(NULL, space, &save);
	__u64 pid;
	if (!command || positive_number(pid_text, INT_MAX, &pid)) return -1;
	*target = pid;
	*phase = 0;
	char *hash = strtok_r(NULL, space, &save);
	if (!strcmp(command, "WATCH") && !hash) {
		*action = "WATCH";
		return 0;
	}
	int begin = !strcmp(command, "BEGIN");
	int policy = !strcmp(command, "POLICY");
	if ((!begin && !policy && strcmp(command, "END")) || !hash || strlen(hash) != 64 ||
	    strspn(hash, "0123456789abcdef") != 64) return -1;
	if (positive_number(strtok_r(NULL, space, &save), ULLONG_MAX, entry)) return -1;
	char *tag = strtok_r(NULL, space, &save);
	if (policy) {
		if (!tag || strtok_r(NULL, space, &save)) return -1;
		for (unsigned i = PRE_MODEL; i <= STOP; i++)
			if (!strcmp(tag, boundaries[i])) *phase = i;
		if (!*phase) return -1;
	} else if (tag) {
		if (!begin || strtok_r(NULL, space, &save)) return -1;
		if (!strcmp(tag, "model")) *phase = RUNTIME_PHASE_MODEL;
		else if (!strcmp(tag, "tool")) *phase = RUNTIME_PHASE_TOOL;
		else if (!strcmp(tag, "continuation")) *phase = RUNTIME_PHASE_CONTINUATION;
		else return -1;
	}
	memcpy(key, hash, 65);
	*action = policy ? "POLICY" : begin ? "BEGIN" : "END";
	return 0;
}

static int clear_epoch(struct watched *record, int gate_fd)
{
	if ((record->generation || record->orphan_gate) &&
	    bpf_map_delete_elem(gate_fd, &record->pid) && errno != ENOENT)
		return -1;
	record->generation = 0;
	record->orphan_gate = 0;
	return 0;
}

/* A successful model outcome retains an already eligible epoch across END and
 * the subsequent gap. Every fresh pre-boundary cuts that epoch, even if the
 * hook denies a tool or opens no new observation window. */
static const char *policy_boundary(struct watched *record, int gate_fd,
				   __u32 tag, const char *key, __u64 entry,
				   __u32 sender, __u64 sender_ticks)
{
	if (gate_fd < 0) return "ERR policy disabled";
	if (entry <= record->last_entry) return "ERR stale boundary";
	int mismatch = (tag == MODEL_OK || tag == TOOL_OK) &&
		       (record->pending != (tag == MODEL_OK ? PRE_MODEL : PRE_TOOL) ||
			strcmp(key, record->pending_key));
	if ((tag != MODEL_OK || mismatch) && clear_epoch(record, gate_fd))
		return "ERR policy map delete";
	record->last_entry = entry;
	record->opening_phase = 0;
	record->pending = 0;
	if (mismatch) return "ERR unmatched policy outcome";
	if (tag == PRE_MODEL || tag == PRE_TOOL) {
		record->pending = tag;
		memcpy(record->pending_key, key, sizeof(record->pending_key));
	}
	if (tag == PRE_MODEL || tag == TOOL_OK) {
		record->opening_phase = tag == PRE_MODEL ? RUNTIME_PHASE_MODEL : RUNTIME_PHASE_CONTINUATION;
		record->opening_pid = sender;
		record->opening_ticks = sender_ticks;
	}
	record->sequence++;
	return "OK";
}

/* A callback can retain an epoch pointer across a concurrent hook. Each epoch
 * occupies its own hash slot until detach, even if publication later fails.
 * Only the TGID gate is revoked. Publish the observation window last so every
 * eligible classified wake can resolve its own fully initialized epoch. */
static int open_window(struct watched *record, int map_fd, int gate_fd, int epoch_fd,
		       struct runtime_window *value, __u64 entry, const char *key)
{
	int eligible = gate_fd >= 0 && value->phase && record->opening_phase == value->phase &&
		record->opening_pid == value->opener_pid && record->opening_ticks == value->opener_start_ticks &&
		record->last_entry == entry;
	if (eligible) {
		struct preference_state epoch = {
			.tgid = record->pid, .opener_pid = value->opener_pid,
			.opener_start_ticks = value->opener_start_ticks,
			.start_ticks = record->start_ticks, .window_id = value->window_id,
			.published_ns = value->published_ns,
			.candidate = value->phase == RUNTIME_PHASE_MODEL ?
				WAKE_CANDIDATE_MODEL_TCP : WAKE_CANDIDATE_HOOK_CONTINUATION
		};
		if (bpf_map_update_elem(epoch_fd, &value->window_id, &epoch, BPF_NOEXIST)) return -1;
		if (bpf_map_update_elem(gate_fd, &record->pid, &value->window_id, BPF_NOEXIST)) return -1;
		record->orphan_gate = 1;
	}
	if (bpf_map_update_elem(map_fd, &record->pid, value, BPF_ANY)) {
		if (eligible) clear_epoch(record, gate_fd);
		return -1;
	}
	if (eligible) {
		record->generation = value->window_id;
		record->orphan_gate = 0;
		record->opening_phase = 0;
	}
	record->window_id = value->window_id;
	record->active = 1;
	memcpy(record->request_key, key, sizeof(record->request_key));
	return 0;
}

void runtime_policy_reap(int map_fd, int gate_fd)
{
	if (gate_fd < 0) return;
	for (unsigned i = 0; i < sizeof(watched)/sizeof(watched[0]); i++) {
		struct watched *record = &watched[i];
		if (!record->pid || record->pidfd < 0) continue;
		struct pollfd pfd = { .fd = record->pidfd, .events = POLLIN };
		if (poll(&pfd, 1, 0) != 1 || !(pfd.revents & (POLLIN | POLLHUP))) continue;
		__u64 prior = record->generation, published = now_ns();
		if (clear_epoch(record, gate_fd)) continue;
		if (record->active && bpf_map_delete_elem(map_fd, &record->pid) && errno != ENOENT) continue;
		printf("{\"type\":\"policy_exit\",\"target_pid\":%u,\"start_ticks\":%llu,"
		       "\"prior_generation\":%llu,\"published_ns\":%llu,\"committed_ns\":%llu}\n",
		       record->pid, record->start_ticks, prior, published, now_ns());
		close(record->pidfd);
		memset(record, 0, sizeof(*record));
	}
}

void runtime_receive_policy(int map_fd, int gate_fd, int epoch_fd, int fd, uid_t allowed_uid)
{
	char data[160], control[CMSG_SPACE(sizeof(struct ucred))], reply[128];
	struct sockaddr_un peer = {0};
	struct iovec iov = { .iov_base = data, .iov_len = sizeof(data) - 1 };
	struct msghdr msg = { .msg_name = &peer, .msg_namelen = sizeof(peer),
		.msg_iov = &iov, .msg_iovlen = 1, .msg_control = control, .msg_controllen = sizeof(control) };
	ssize_t size = recvmsg(fd, &msg, 0);
	if (size < 0) return;
	struct ucred *cred = NULL;
	const char *result = "ERR invalid marker", *action = "INVALID";
	char key[65] = {0};
	__u32 target = 0, sender = 0, parent, phase = 0;
	__u64 sender_ticks = 0, prior_generation = 0, preference_epoch = 0;
	__u64 entry = 0, published = 0, committed = 0, window_id = 0, ticks = 0;
	uid_t owner;
	struct watched *record = NULL;
	for (struct cmsghdr *c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c))
		if (c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_CREDENTIALS &&
		    c->cmsg_len >= CMSG_LEN(sizeof(struct ucred))) cred = (void *)CMSG_DATA(c);
	if (!cred || msg.msg_flags & (MSG_TRUNC | MSG_CTRUNC)) goto answer;
	sender = cred->pid;
	data[size] = 0;
	if (memchr(data, 0, size)) goto answer;
	if (parse_marker(data, &action, &target, key, &entry, &phase)) goto answer;
	if ((gate_fd >= 0) != (epoch_fd >= 0)) { result = "ERR policy maps"; goto answer; }
	if (identity(target, &ticks, &parent, &owner) || owner != allowed_uid) {
		result = "ERR target identity"; goto answer;
	}
	for (int i = 0; i < 16; i++)
		if (watched[i].pid == target) { record = &watched[i]; break; }
	if (!strcmp(action, "WATCH")) {
		if (cred->uid != 0 || parent != sender) { result = "ERR watcher identity"; goto answer; }
		if (!record)
			for (int i = 0; i < 16; i++)
				if (!watched[i].pid) { record = &watched[i]; break; }
		if (!record) { result = "ERR watch capacity"; goto answer; }
		if (record->active || (gate_fd >= 0 && record->pid)) { result = "ERR existing watch"; goto answer; }
		int pidfd = gate_fd >= 0 ? syscall(SYS_pidfd_open, target, 0) : -1;
		if (gate_fd >= 0 && pidfd < 0) { result = "ERR watch pidfd"; goto answer; }
		*record = (struct watched){ .pid = target, .start_ticks = ticks, .pidfd = pidfd,
			.last_entry = gate_fd >= 0 ? now_ns() : 0 };
		result = "OK"; goto answer;
	}
	if (cred->uid != allowed_uid || !record || record->start_ticks != ticks ||
	    !is_descendant(sender, record, allowed_uid, &sender_ticks) ||
	    (phase && (sender == target || !sender_ticks))) {
		result = "ERR hook identity"; goto answer;
	}
	published = now_ns();
	if (entry > published) { result = "ERR marker timestamp"; goto answer; }
	/* A failed rollback leaves a cold gate with no matching observation. Retry
	 * its deletion before accepting another transaction for this lifetime. */
	if (record->orphan_gate && clear_epoch(record, gate_fd)) {
		result = "ERR policy map delete"; goto answer;
	}
	if (!strcmp(action, "POLICY")) {
		prior_generation = record->generation;
		result = policy_boundary(record, gate_fd, phase, key, entry, sender, sender_ticks);
		if (!strcmp(result, "OK")) {
			committed = now_ns();
			window_id = record->sequence;
		}
		goto answer;
	}
	if (gate_fd >= 0 && entry < record->last_entry) {
		result = "ERR stale marker"; goto answer;
	}
	if (!strcmp(action, "BEGIN")) {
		if (record->active) { result = "ERR overlapping window"; goto answer; }
		struct runtime_window value = { .start_ticks = ticks, .window_id = ++next_window,
			.published_ns = published, .deadline_ns = published + 120000000000ULL,
			.phase = phase, .opener_pid = phase ? sender : 0,
			.opener_start_ticks = phase ? sender_ticks : 0 };
		if (open_window(record, map_fd, gate_fd, epoch_fd, &value, entry, key)) {
			result = "ERR map update"; goto answer;
		}
		if (record->generation == value.window_id) preference_epoch = value.window_id;
	} else {
		if (!record->active || strcmp(record->request_key, key)) {
			result = "ERR unmatched outcome"; goto answer;
		}
		if (bpf_map_delete_elem(map_fd, &target)) { result = "ERR map delete"; goto answer; }
		record->active = 0;
	}
	committed = now_ns();
	window_id = record->window_id;
	result = "OK";
answer:
	if (committed) snprintf(reply, sizeof(reply), "OK %llu %llu %llu", window_id, published, committed);
	else snprintf(reply, sizeof(reply), "%s", result);
	if (msg.msg_namelen > sizeof(sa_family_t))
		sendto(fd, reply, strlen(reply), MSG_NOSIGNAL, (struct sockaddr *)&peer, msg.msg_namelen);
	/* Only validated fixed action names, numeric identity/time, and hash keys. */
	if (strlen(key) != 64 || strspn(key, "0123456789abcdef") != 64) key[0] = 0;
	if (!strcmp(action, "POLICY")) {
		printf("{\"type\":\"policy_marker\",\"action\":\"POLICY\",\"boundary\":\"%s\","
		       "\"result\":\"%s\",\"target_pid\":%u,\"start_ticks\":%llu,\"sender_pid\":%u,"
		       "\"sender_uid\":%u,\"sender_start_ticks\":%llu,\"request_key\":\"%s\","
		       "\"hook_entry_ns\":%llu,\"published_ns\":%llu,\"committed_ns\":%llu,"
		       "\"sequence\":%llu,\"prior_generation\":%llu,\"generation\":%llu}\n",
		       boundaries[phase], result, target, ticks, sender, cred ? cred->uid : (uid_t)-1,
		       sender_ticks, key, entry, published, committed, window_id,
		       prior_generation, record ? record->generation : 0);
		return;
	}
	printf("{\"type\":\"runtime_marker\",\"action\":\"%s\",\"result\":\"%s\","
	       "\"target_pid\":%u,\"sender_pid\":%u,\"sender_uid\":%u,\"start_ticks\":%llu,"
	       "\"request_key\":\"%s\",\"hook_entry_ns\":%llu,\"window_id\":%llu,"
	       "\"published_ns\":%llu,\"committed_ns\":%llu,\"boosted\":false",
	       action, result, target, sender, cred ? cred->uid : (uid_t)-1, ticks,
	       key, entry, window_id, published, committed);
	if (committed && phase)
		printf(",\"phase\":%u,\"opener_pid\":%u,\"opener_start_ticks\":%llu", phase, sender, sender_ticks);
	if (committed && gate_fd >= 0 && !strcmp(action, "BEGIN"))
		printf(",\"preference_epoch\":%llu", preference_epoch);
	puts("}");
}

void runtime_receive(int map_fd, int fd, uid_t allowed_uid)
{
	runtime_receive_policy(map_fd, -1, -1, fd, allowed_uid);
}
