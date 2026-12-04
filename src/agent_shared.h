/* SPDX-License-Identifier: GPL-2.0 */
#ifndef AGENT_SHARED_H
#define AGENT_SHARED_H

#ifndef __VMLINUX_H__
#include <linux/types.h>
#endif

#define AGENT_MAX_SIGNALS 1024
#define AGENT_SLICE_NS 2000000ULL
#define AGENT_EXIT_REASON_LEN 128
/* Coding-agent model windows exceeded the initial 512-pair observation cap.
 * Keep a finite per-window bound while covering the measured longer requests.
 */
#define AGENT_RUNTIME_MAX_EVENTS 2048
#define AGENT_RUNTIME_WINDOW_NS 120000000000ULL
#define AGENT_WAKE_STACK_DEPTH 48
#define AGENT_WAKE_STACK_ENTRIES 2048
#define AGENT_WAKE_ANCESTOR_LIMIT 4
/* Outside Linux's negative errno range returned by bpf_get_stackid(). */
#define AGENT_WAKE_STACK_NONE (-4096)

enum agent_phase {
	AGENT_REQUEST_READY = 1,
	AGENT_RESPONSE_READY = 2,
};

/* Key: initial-PID-namespace TGID. Replace the complete value for each event. */
struct agent_signal {
	__u64 deadline_ns; /* CLOCK_MONOTONIC; checked at enqueue */
	__u64 start_ticks; /* /proc/<tgid>/stat field 22, initial time namespace */
	__u32 credit;     /* exactly one preferred admission, atomically consumed */
	__u32 phase;
	__u64 event_id;   /* controller-validated event identity */
	__u64 published_ns; /* timestamp immediately before map update */
	__u32 observed;   /* first matching wake claimed with atomic CAS */
	__u32 reserved;
};

enum agent_trace_type {
	AGENT_TRACE_ENQUEUE = 1,
	AGENT_TRACE_RUNNING = 2,
};

/* Kernel timestamps share CLOCK_MONOTONIC with the host controller/workload. */
struct agent_trace {
	__u64 event_id;
	__u64 ts_ns;
	__u32 tgid;
	__u32 tid;
	__u32 type;
	__u32 phase;
	__u64 enq_flags;
	__u32 boosted;
	__u32 reserved;
};

enum runtime_phase {
	RUNTIME_PHASE_MODEL = 1,
	RUNTIME_PHASE_TOOL = 2,
	RUNTIME_PHASE_CONTINUATION = 3,
};

enum wake_class {
	WAKE_CLASS_OTHER = 0,
	WAKE_CLASS_TCP_READABLE_EPOLL = 1,
	WAKE_CLASS_EXIT_PIPE_EPOLL = 2,
};

enum wake_candidate {
	WAKE_CANDIDATE_NONE = 0,
	WAKE_CANDIDATE_MODEL_TCP = 1,
	WAKE_CANDIDATE_HOOK_CONTINUATION = 2,
};

/* Real-runtime request windows are observational only: never boost from this
 * map. Key: the verified initial-namespace Codex TGID, not its hook helper PID.
 */
struct runtime_window {
	__u64 start_ticks;
	__u64 window_id;
	__u64 published_ns;
	__u64 deadline_ns;
	__u32 observed; /* atomic wake index; at most MAX_EVENTS pairs are emitted */
	__u32 phase;
	__u32 opener_pid; /* authenticated TGID of the hook that opened the window */
	__u64 opener_start_ticks;
};

enum runtime_trace_type {
	RUNTIME_TRACE_ENQUEUE = 1,
	RUNTIME_TRACE_RUNNING = 2,
};

/* Waker identity is the task executing sched_waking, not a claim about which
 * packet, stream chunk, or logical future caused the target to wake.
 */
struct runtime_trace {
	__u64 window_id;
	__u64 seq;
	__u64 ts_ns;
	__u64 waking_ns;
	__u32 tgid;
	__u32 tid;
	__u32 waker_tgid;
	__u32 waker_tid;
	__u32 type;
	__s32 wake_stack_id;
	__u64 enq_flags;
	__u64 wake_stack_done_ns;
	__u64 waker_start_ticks;
	__s32 waker_target_depth;
	__u32 wake_candidate; /* classified in sched_waking; copied unchanged at running */
};

_Static_assert(sizeof(struct runtime_window) == 56, "runtime window ABI");
_Static_assert(sizeof(struct runtime_trace) == 88, "runtime trace ABI");

enum agent_stat {
	STAT_INIT,
	STAT_EXIT,
	STAT_SELECT_CPU,
	STAT_ENQUEUE,
	STAT_DISPATCH,
	STAT_RUNNING,
	STAT_NORMAL_ENQUEUE,
	STAT_BOOST_REQUEST_READY,
	STAT_BOOST_RESPONSE_READY,
	STAT_EXPIRED,
	STAT_NO_CREDIT,
	STAT_ID_MISMATCH,
	STAT_NORMAL_DISPATCH,
	STAT_BOOST_DISPATCH,
	STAT_FAIRNESS_TURN,
	STAT_WAKE_OBSERVED,
	STAT_NONWAKE,
	STAT_TRACE_DROPPED,
	STAT_RUNTIME_WAKE,
	STAT_RUNTIME_RUNNING,
	STAT_RUNTIME_TRACE_DROPPED,
	STAT_RUNTIME_BUDGET_EXHAUSTED,
	STAT_COUNT,
};

#ifndef __VMLINUX_H__
static const char *const agent_stat_names[STAT_COUNT] = {
	[STAT_INIT] = "init",
	[STAT_EXIT] = "exit",
	[STAT_SELECT_CPU] = "select_cpu",
	[STAT_ENQUEUE] = "enqueue",
	[STAT_DISPATCH] = "dispatch",
	[STAT_RUNNING] = "running",
	[STAT_NORMAL_ENQUEUE] = "normal_enqueue",
	[STAT_BOOST_REQUEST_READY] = "boost_request_ready",
	[STAT_BOOST_RESPONSE_READY] = "boost_response_ready",
	[STAT_EXPIRED] = "expired",
	[STAT_NO_CREDIT] = "no_credit",
	[STAT_ID_MISMATCH] = "id_mismatch",
	[STAT_NORMAL_DISPATCH] = "normal_dispatch",
	[STAT_BOOST_DISPATCH] = "boost_dispatch",
	[STAT_FAIRNESS_TURN] = "fairness_turn",
	[STAT_WAKE_OBSERVED] = "wake_observed",
	[STAT_NONWAKE] = "nonwake",
	[STAT_TRACE_DROPPED] = "trace_dropped",
	[STAT_RUNTIME_WAKE] = "runtime_wake",
	[STAT_RUNTIME_RUNNING] = "runtime_running",
	[STAT_RUNTIME_TRACE_DROPPED] = "runtime_trace_dropped",
	[STAT_RUNTIME_BUDGET_EXHAUSTED] = "runtime_budget_exhausted",
};
#endif

#endif
