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

void watch_for_test(__u32 target, __u64 ticks)
{
	/* WATCH is privileged. Seed just the registration it normally records. */
	memset(watched, 0, sizeof(watched));
	watched[0] = (struct watched){ .pid = target, .start_ticks = ticks };
	memset(&last_window, 0, sizeof(last_window));
	updates = 0;
}

int bpf_map_update_elem(int fd, const void *key, const void *value, __u64 flags)
{
	(void)fd;
	(void)key;
	(void)flags;
	last_window = *(const struct runtime_window *)value;
	updates++;
	return 0;
}

int bpf_map_delete_elem(int fd, const void *key)
{
	(void)fd;
	(void)key;
	return 0;
}

int opener_matches(__u32 phase, __u32 pid, __u64 ticks)
{
	return updates == 1 && last_window.phase == phase && last_window.opener_pid == pid &&
	       last_window.opener_start_ticks == ticks;
}
