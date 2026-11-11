/* SPDX-License-Identifier: GPL-2.0 */
/* Agent-state admission policy, built against the running kernel's BTF.
 * The basic struct_ops/DSQ mechanism follows Linux v7.0 scx_simple; the
 * signal admission and bounded two-queue policy are this project's changes.
 */
/* bpftool can emit anonymous-member forward declarations from this
 * distribution kernel's BTF. Ignore that generated-header warning only.
 */
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wmissing-declarations"
#include "vmlinux.h"
#pragma clang diagnostic pop
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_core_read.h>
#include <bpf/bpf_tracing.h>
#include "agent_shared.h"

char LICENSE[] SEC("license") = "GPL";

/* These signatures are checked against the target Linux 7.0 kernel BTF.
 * sched_ext is not a stable ABI: in particular, newer kernels may add an
 * argument to scx_bpf_dsq_move_to_local().
 */
extern s32 scx_bpf_create_dsq(u64 dsq_id, s32 node) __ksym;
extern void scx_bpf_dsq_insert(struct task_struct *p, u64 dsq_id,
			       u64 slice, u64 enq_flags) __ksym;
extern bool scx_bpf_dsq_move_to_local(u64 dsq_id) __ksym;
extern s32 scx_bpf_select_cpu_dfl(struct task_struct *p, s32 prev_cpu,
				 u64 wake_flags, bool *is_idle) __ksym;

#define NORMAL_DSQ 0
#define BOOST_DSQ 1
#define NSEC_PER_SEC 1000000000ULL
#define STRUCT_OPS(name, args...) SEC("struct_ops/" #name) BPF_PROG(name, ##args)
#define STRUCT_OPS_SLEEPABLE(name, args...) \
	SEC("struct_ops.s/" #name) BPF_PROG(name, ##args)

const volatile __u64 user_hz = 100;
const volatile bool boosts_enabled = true;

__u32 exit_kind;
__s64 exit_code;
char exit_reason[AGENT_EXIT_REASON_LEN];

struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, AGENT_MAX_SIGNALS);
	__type(key, __u32);
	__type(value, struct agent_signal);
} signals SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, STAT_COUNT);
	__type(key, __u32);
	__type(value, __u64);
} stats SEC(".maps");

/* Each CPU owes normal work a first attempt after one boosted dispatch.
 * No state is shared across CPUs, and this is a dispatch-opportunity bound,
 * not a wall-time guarantee or a globally reserved percentage of CPU time.
 */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, __u32);
} normal_due SEC(".maps");

static __always_inline void stat_inc(__u32 index)
{
	__u64 *count = bpf_map_lookup_elem(&stats, &index);

	if (count)
		__sync_fetch_and_add(count, 1);
}

/* One event grants at most one expedited enqueue across all threads of
 * its TGID. The credit reserves a slice; it does not measure CPU consumed.
 * Map replacement and queue insertion can overlap: an event cannot revoke
 * an admission already in flight or a task already on the expedited DSQ.
 */
static __always_inline bool take_boost(struct task_struct *p)
{
	__u32 tgid = p->tgid;
	struct agent_signal *signal;
	__u64 start_ns, ticks_per_second;
	__u32 phase;

	if (!boosts_enabled)
		return false;
	signal = bpf_map_lookup_elem(&signals, &tgid);
	if (!signal)
		return false;
	phase = signal->phase;
	if (phase != AGENT_LOCAL && phase != AGENT_RETURN)
		return false;
	if (bpf_ktime_get_ns() >= signal->deadline_ns) {
		stat_inc(STAT_EXPIRED);
		return false;
	}

	/* /proc/<tgid>/stat field 22 uses nsec_to_clock_t(start_boottime).
	 * Initial PID/time namespaces are a documented host-only precondition;
	 * init validates that USER_HZ is an exact divisor of NSEC_PER_SEC.
	 * Reading the group leader associates all threads with one identity.
	 */
	ticks_per_second = user_hz;
	if (!ticks_per_second || ticks_per_second > NSEC_PER_SEC)
		return false;
	start_ns = BPF_CORE_READ(p, group_leader, start_boottime);
	if (start_ns / (NSEC_PER_SEC / ticks_per_second) != signal->start_ticks) {
		stat_inc(STAT_ID_MISMATCH);
		return false;
	}
	if (__sync_val_compare_and_swap(&signal->credit, 1, 0) != 1) {
		stat_inc(STAT_NO_CREDIT);
		return false;
	}
	stat_inc(phase == AGENT_LOCAL ? STAT_BOOST_LOCAL : STAT_BOOST_RETURN);
	return true;
}

s32 STRUCT_OPS(agent_select_cpu, struct task_struct *p, s32 prev_cpu,
	       u64 wake_flags)
{
	bool idle = false;

	stat_inc(STAT_SELECT_CPU);
	/* Deliberately do not directly enqueue on idle CPUs: this fast path
	 * must not bypass agent_enqueue's signal handling and accounting.
	 */
	return scx_bpf_select_cpu_dfl(p, prev_cpu, wake_flags, &idle);
}

void STRUCT_OPS(agent_enqueue, struct task_struct *p, u64 enq_flags)
{
	bool boost;

	stat_inc(STAT_ENQUEUE);
	boost = take_boost(p);
	if (!boost)
		stat_inc(STAT_NORMAL_ENQUEUE);
	scx_bpf_dsq_insert(p, boost ? BOOST_DSQ : NORMAL_DSQ,
			   AGENT_SLICE_NS, enq_flags);
}

void STRUCT_OPS(agent_dispatch, s32 cpu, struct task_struct *prev)
{
	__u32 zero = 0;
	__u32 *due = bpf_map_lookup_elem(&normal_due, &zero);

	stat_inc(STAT_DISPATCH);
	/* The first attempt after a boosted dispatch always favors normal
	 * work. A failed move means no task eligible for this CPU was moved.
	 */
	if ((!due || *due) && scx_bpf_dsq_move_to_local(NORMAL_DSQ)) {
		if (due) {
			*due = 0;
			stat_inc(STAT_FAIRNESS_TURN);
		}
		stat_inc(STAT_NORMAL_DISPATCH);
		return;
	}
	if (scx_bpf_dsq_move_to_local(BOOST_DSQ)) {
		if (due)
			*due = 1;
		stat_inc(STAT_BOOST_DISPATCH);
		return;
	}
	/* Keep the CPU working when there is no eligible expedited task. */
	if (scx_bpf_dsq_move_to_local(NORMAL_DSQ)) {
		if (due)
			*due = 0;
		stat_inc(STAT_NORMAL_DISPATCH);
	}
}

void STRUCT_OPS(agent_running, struct task_struct *p)
{
	stat_inc(STAT_RUNNING);
}

s32 STRUCT_OPS_SLEEPABLE(agent_init)
{
	__u64 hz = user_hz;
	s32 error;

	stat_inc(STAT_INIT);
	/* Match kernel nsec_to_clock_t's exact divisor branch. */
	if (!hz || hz > NSEC_PER_SEC || NSEC_PER_SEC % hz)
		return -22; /* -EINVAL */
	error = scx_bpf_create_dsq(NORMAL_DSQ, -1);
	if (error)
		return error;
	return scx_bpf_create_dsq(BOOST_DSQ, -1);
}

void STRUCT_OPS(agent_exit, struct scx_exit_info *info)
{
	stat_inc(STAT_EXIT);
	exit_code = info->exit_code;
	bpf_probe_read_kernel_str(exit_reason, sizeof(exit_reason), info->reason);
	/* Publish kind last so userspace does not observe an unfinished record. */
	__sync_lock_test_and_set(&exit_kind, (__u32)info->kind);
}

SEC(".struct_ops.link")
struct sched_ext_ops agent_ops = {
	.select_cpu = (void *)agent_select_cpu,
	.enqueue = (void *)agent_enqueue,
	.dispatch = (void *)agent_dispatch,
	.running = (void *)agent_running,
	.init = (void *)agent_init,
	.exit = (void *)agent_exit,
	.flags = SCX_OPS_SWITCH_PARTIAL,
	.timeout_ms = 5000,
	.name = "agent_demo",
};
