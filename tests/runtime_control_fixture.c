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

struct runtime_window last_window;
unsigned int updates;
unsigned int window_deletes;
static struct preference_state last_policy;
static int has_policy;
unsigned int policy_updates;
#define TEST_POLICY_FD 42

void watch_for_test(__u32 target, __u64 ticks)
{
	/* WATCH is privileged. Seed just the registration it normally records. */
	memset(watched, 0, sizeof(watched));
	watched[0] = (struct watched){ .pid = target, .start_ticks = ticks, .pidfd = -1 };
	memset(&last_window, 0, sizeof(last_window));
	updates = 0;
	window_deletes = 0;
	has_policy = 0;
	policy_updates = 0;
}

void arm_for_reaping(int pidfd)
{
	watched[0].pidfd = pidfd;
	watched[0].active = 1;
	watched[0].generation = watched[0].window_id = 1;
	last_policy = (struct preference_state){
		.start_ticks = watched[0].start_ticks, .window_id = 1,
		.candidate = WAKE_CANDIDATE_MODEL_TCP, .activation_ns = 1,
	};
	has_policy = 1;
}

__u32 registered_pid(void)
{
	return watched[0].pid;
}

int bpf_map_update_elem(int fd, const void *key, const void *value, __u64 flags)
{
	(void)key;
	if (fd == TEST_POLICY_FD) {
		if (has_policy && flags == BPF_NOEXIST) {
			errno = EEXIST;
			return -EEXIST;
		}
		last_policy = *(const struct preference_state *)value;
		has_policy = 1;
		policy_updates++;
		return 0;
	}
	last_window = *(const struct runtime_window *)value;
	updates++;
	return 0;
}

int bpf_map_delete_elem(int fd, const void *key)
{
	(void)key;
	if (fd == TEST_POLICY_FD) {
		if (!has_policy) {
			errno = ENOENT;
			return -ENOENT;
		}
		has_policy = 0;
	} else window_deletes++;
	return 0;
}

__u64 policy_generation(void)
{
	return has_policy ? last_policy.window_id : 0;
}

int cold_policy_for(__u64 ticks, __u32 candidate)
{
	return has_policy && last_policy.start_ticks == ticks &&
	       !last_policy.activation_ns && last_policy.candidate == candidate && !last_policy.admissions;
}

int opener_matches(__u32 phase, __u32 pid, __u64 ticks)
{
	return updates == 1 && last_window.phase == phase && last_window.opener_pid == pid &&
	       last_window.opener_start_ticks == ticks;
}
