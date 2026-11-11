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
	AGENT_LOCAL = 1,
	AGENT_WAIT = 2,
	AGENT_RETURN = 3,
};

/* Key: initial-PID-namespace TGID. Replace the complete value for each event. */
struct agent_signal {
	__u64 deadline_ns; /* CLOCK_MONOTONIC; checked at enqueue */
	__u64 start_ticks; /* /proc/<tgid>/stat field 22, initial time namespace */
	__u32 credit;     /* exactly one preferred admission, atomically consumed */
	__u32 phase;
};

enum agent_stat {
	STAT_INIT,
	STAT_EXIT,
	STAT_SELECT_CPU,
	STAT_ENQUEUE,
	STAT_DISPATCH,
	STAT_RUNNING,
	STAT_NORMAL_ENQUEUE,
	STAT_BOOST_LOCAL,
	STAT_BOOST_RETURN,
	STAT_EXPIRED,
	STAT_NO_CREDIT,
	STAT_ID_MISMATCH,
	STAT_NORMAL_DISPATCH,
	STAT_BOOST_DISPATCH,
	STAT_FAIRNESS_TURN,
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
	[STAT_BOOST_LOCAL] = "boost_local",
	[STAT_BOOST_RETURN] = "boost_return",
	[STAT_EXPIRED] = "expired",
	[STAT_NO_CREDIT] = "no_credit",
	[STAT_ID_MISMATCH] = "id_mismatch",
	[STAT_NORMAL_DISPATCH] = "normal_dispatch",
	[STAT_BOOST_DISPATCH] = "boost_dispatch",
	[STAT_FAIRNESS_TURN] = "fairness_turn",
};
#endif

#endif
