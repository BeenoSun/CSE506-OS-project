/* SPDX-License-Identifier: GPL-2.0 */
#ifndef AGENT_SHARED_H
#define AGENT_SHARED_H

#ifndef __VMLINUX_H__
#include <linux/types.h>
#endif

#define AGENT_MAX_SIGNALS 1024
#define AGENT_SLICE_NS 2000000ULL
#define AGENT_EXIT_REASON_LEN 128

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
};
#endif

#endif
