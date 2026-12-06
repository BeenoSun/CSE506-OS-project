/* Test the real controller with an in-memory BPF map. */
#include "../src/runtime_control.c"

int marker_phase(char *message)
{
	const char *action;
	__u32 target, phase;
	__u64 entry;
	char key[65];

	if (parse_marker(message, &action, &target, key, &entry, &phase))
		return -1;
	return phase;
}

enum { WINDOW_FD = 41, GATE_FD = 42, EPOCH_FD = 43 };
static struct runtime_window last_window;
static __u32 window_tgid, gate_tgid;
static __u64 gate_generation;
static struct preference_state epochs[32];
unsigned int epoch_count, updates, window_deletes, policy_updates, invalid_epoch_edits;
static int failed_update_fd, failed_delete_fd;
static char operations[256];

static int error_number(int code)
{
	errno = code;
	return -code;
}

static void note(char operation)
{
	size_t count = strlen(operations);
	if (count < sizeof(operations) - 1) operations[count] = operation;
}

const char *map_calls(void)
{
	return operations;
}

void fail_next(int update_fd, int delete_fd)
{
	memset(operations, 0, sizeof(operations));
	failed_update_fd = update_fd;
	failed_delete_fd = delete_fd;
}

static struct preference_state *epoch_by_id(__u64 generation)
{
	for (unsigned int i = 0; i < epoch_count; i++)
		if (epochs[i].window_id == generation) return &epochs[i];
	return NULL;
}

void watch_for_test(__u32 target, __u64 ticks)
{
	/* WATCH is privileged. Seed the registration it normally records. */
	memset(watched, 0, sizeof(watched));
	watched[0] = (struct watched){ .pid = target, .start_ticks = ticks, .pidfd = -1 };
	memset(&last_window, 0, sizeof(last_window));
	window_tgid = gate_tgid = 0;
	gate_generation = 0;
	epoch_count = updates = window_deletes = policy_updates = invalid_epoch_edits = 0;
	fail_next(-1, -1);
}

void arm_for_reaping(int pidfd)
{
	watched[0].pidfd = pidfd;
	watched[0].active = 1;
	watched[0].generation = watched[0].window_id = 1;
	gate_tgid = window_tgid = watched[0].pid;
	gate_generation = last_window.window_id = 1;
	epochs[epoch_count++] = (struct preference_state){
		.start_ticks = watched[0].start_ticks, .tgid = gate_tgid, .window_id = 1,
		.candidate = WAKE_CANDIDATE_MODEL_TCP, .activation_ns = 1,
	};
}

__u32 registered_pid(void)
{
	return watched[0].pid;
}

int bpf_map_update_elem(int fd, const void *key, const void *value, __u64 flags)
{
	note(fd == EPOCH_FD ? 'E' : fd == GATE_FD ? 'G' : fd == WINDOW_FD ? 'W' : '?');
	if (fd == failed_update_fd) {
		failed_update_fd = -1;
		return error_number(EIO);
	}
	if (fd == EPOCH_FD) {
		__u64 generation = *(const __u64 *)key;
		const struct preference_state *epoch = value;
		if (flags != BPF_NOEXIST || epoch_by_id(generation)) {
			invalid_epoch_edits++;
			return error_number(EEXIST);
		}
		if (!generation || generation != epoch->window_id)
			return error_number(EINVAL);
		if (epoch_count == sizeof(epochs) / sizeof(epochs[0]))
			return error_number(ENOSPC);
		epochs[epoch_count++] = *epoch;
		return 0;
	}
	if (fd == GATE_FD) {
		const __u64 generation = *(const __u64 *)value;
		if (flags != BPF_NOEXIST || gate_tgid) return error_number(EEXIST);
		struct preference_state *epoch = epoch_by_id(generation);
		if (!epoch || epoch->tgid != *(const __u32 *)key) return error_number(EINVAL);
		gate_tgid = epoch->tgid;
		gate_generation = generation;
		policy_updates++;
		return 0;
	}
	if (fd != WINDOW_FD) return error_number(EBADF);
	window_tgid = *(const __u32 *)key;
	last_window = *(const struct runtime_window *)value;
	updates++;
	return 0;
}

int bpf_map_delete_elem(int fd, const void *key)
{
	note(fd == EPOCH_FD ? 'e' : fd == GATE_FD ? 'g' : fd == WINDOW_FD ? 'w' : '?');
	if (fd == EPOCH_FD) {
		invalid_epoch_edits++;
		return error_number(EPERM);
	}
	if (fd == failed_delete_fd) {
		failed_delete_fd = -1;
		return error_number(EIO);
	}
	__u32 tgid = *(const __u32 *)key;
	if (fd == GATE_FD) {
		if (gate_tgid != tgid) return error_number(ENOENT);
		gate_tgid = 0;
		gate_generation = 0;
		return 0;
	}
	if (fd != WINDOW_FD) return error_number(EBADF);
	if (window_tgid != tgid) return error_number(ENOENT);
	window_tgid = 0;
	window_deletes++;
	return 0;
}

__u64 policy_generation(void)
{
	return gate_generation;
}

__u64 trace_generation(void)
{
	return window_tgid ? last_window.window_id : 0;
}

__u64 last_epoch(void)
{
	return epoch_count ? epochs[epoch_count - 1].window_id : 0;
}

__u64 epoch_published_ns(__u64 generation)
{
	const struct preference_state *epoch = epoch_by_id(generation);
	return epoch ? epoch->published_ns : 0;
}

int cold_epoch_for(__u64 window_id, __u32 target, __u64 ticks, __u32 candidate,
		   __u32 opener, __u64 opener_ticks)
{
	const struct preference_state *epoch = epoch_by_id(window_id);
	return epoch && epoch->tgid == target && epoch->start_ticks == ticks &&
	       !epoch->activation_ns && epoch->candidate == candidate && !epoch->admissions &&
	       epoch->opener_pid == opener && epoch->opener_start_ticks == opener_ticks;
}

int opener_matches(__u32 phase, __u32 pid, __u64 ticks)
{
	return updates == 1 && last_window.phase == phase && last_window.opener_pid == pid &&
	       last_window.opener_start_ticks == ticks;
}
