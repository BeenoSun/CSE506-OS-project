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
#define AGENT_RUNTIME_MAX_EVENTS 2048U
/* On-device inference can keep a single recorded model request active much longer. */
#define AGENT_REPLAY_MAX_EVENTS 32768U
#define AGENT_RUNTIME_WINDOW_NS 120000000000ULL
#define AGENT_WAKE_STACK_DEPTH 48
#define AGENT_WAKE_STACK_ENTRIES 2048
#define AGENT_WAKE_ANCESTOR_LIMIT 4
/* Outside Linux's negative errno range returned by bpf_get_stackid(). */
#define AGENT_WAKE_STACK_NONE (-4096)
#define AGENT_POLICY_MAX_ADMISSIONS 16U
#define AGENT_POLICY_MAX_EPOCHS 8192U
#define AGENT_POLICY_TTL_NS 5000000000ULL
#define AGENT_POLICY_EXPIRED (1U << 31)
#define AGENT_REFINED_K 4U
#define AGENT_REFINED_TTL_NS 1000000000ULL
#define AGENT_REFINED_UNLIMITED ((__u32)-1)
#define AGENT_REFINED_CONFLICT ((__u32)-1)
#define AGENT_REFINED_BALANCE_BITS 4U
#define AGENT_REFINED_BALANCE_MASK ((1U << AGENT_REFINED_BALANCE_BITS) - 1)
#define AGENT_REFINED_EXPIRED AGENT_REFINED_BALANCE_MASK
#define AGENT_REFINED_MAX_REVISION ((1U << (27 - AGENT_REFINED_BALANCE_BITS)) - 1)
#define AGENT_REFINED_MAX_OFFSET ((1ULL << 37) - 1)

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

enum real_policy_mode {
	REAL_POLICY_OFF, REAL_POLICY_SINGLE, REAL_POLICY_PROCESS, REAL_POLICY_REFINED,
};

enum policy_event_kind {
	POLICY_ACTIVATE = 1, POLICY_ADMIT, POLICY_BUDGET, POLICY_EXPIRE, POLICY_EXIT, POLICY_REFRESH,
};

/* Created once for a unique window_id, retained until detach. A separate
 * TGID gate selects the eligible epoch. The refined response path owns the
 * packed word; the continuation and legacy paths use activation/admissions.
 */
struct preference_state {
	__u64 start_ticks;
	__u64 window_id;
	__u64 activation_ns;
	__u32 candidate;
	__u32 admissions; /* count, plus AGENT_POLICY_EXPIRED when observed late */
	__u32 tgid;
	__u32 opener_pid;
	__u64 opener_start_ticks;
	__u64 published_ns;
	__u64 refined_word;
};

struct policy_event {
	__u64 window_id, start_ticks, activation_ns, ts_ns, waking_ns, enq_flags;
	__u32 tgid, tid, kind, candidate, ordinal, revision;
	__u32 remaining_before, remaining_after;
	__u64 signal_ns;
};

struct refined_change {
	__u64 activation_ns;
	__u32 revision, remaining_before, remaining_after, ordinal;
};

#if defined(__VMLINUX_H__) || defined(AGENT_POLICY_TEST)
/* BPF v3 uses aligned loads. Its LLVM target has no separate monotonic-load
 * instruction. Host pthread tests express the same load using a C atomic.
 */
#ifdef __VMLINUX_H__
#define POLICY_LOAD(value) (*(volatile __typeof__(value) *)&(value))
#else
#define POLICY_LOAD(value) __atomic_load_n(&(value), __ATOMIC_RELAXED)
#endif

static inline int policy_owner_matches(const struct preference_state *state, __u64 window_id,
				       __u32 tgid, __u64 start_ticks)
{
	return window_id && start_ticks && state->window_id == window_id &&
		state->tgid == tgid && state->start_ticks == start_ticks;
}

static inline int policy_epoch_matches(const struct preference_state *state, __u64 window_id,
				       __u64 start_ticks, __u32 candidate)
{
	return candidate && state->candidate == candidate && state->window_id == window_id &&
		state->start_ticks == start_ticks;
}

static inline int policy_activate_process(struct preference_state *state, __u64 window_id,
					  __u64 start_ticks, __u32 candidate, __u64 now)
{
	return policy_epoch_matches(state, window_id, start_ticks, candidate) && now &&
		__sync_val_compare_and_swap(&state->activation_ns, 0, now) == 0;
}

static inline int policy_single_matches(const struct preference_state *state, __u64 window_id,
					__u64 start_ticks, __u32 candidate,
					__u64 activation_ns, __u64 now)
{
	return policy_epoch_matches(state, window_id, start_ticks, candidate) && activation_ns &&
		now >= activation_ns && now - activation_ns < AGENT_POLICY_TTL_NS;
}

static inline __u32 policy_claim_process(struct preference_state *state, __u64 now, __u32 *ordinal)
{
	__u64 activation = POLICY_LOAD(state->activation_ns);
	__u32 used = POLICY_LOAD(state->admissions);

	if (!activation || now < activation)
		return 0;
	/* A failed CAS observed at least one newly spent slot, or terminal
	 * expiry. There can be at most MAX_ADMISSIONS such changes per epoch.
	 */
	for (unsigned int i = 0; i < AGENT_POLICY_MAX_ADMISSIONS; i++) {
		if (used >= AGENT_POLICY_MAX_ADMISSIONS)
			break;
		int expired = now - activation >= AGENT_POLICY_TTL_NS;
		__u32 next = expired ? (used | AGENT_POLICY_EXPIRED) : used + 1;
		__u32 prior = __sync_val_compare_and_swap(&state->admissions, used, next);
		if (prior == used) {
			*ordinal = expired ? used : next;
			return expired ? POLICY_EXPIRE : POLICY_ADMIT;
		}
		used = prior;
	}
	return 0;
}

/* Response word, high to low: exact latest ns since epoch publication (37),
 * signal revision (23), remaining credits or explicit expiry (4). A 120s
 * observation window fits in the 137s offset range without clock rounding.
 * Capture both sides of the successful CAS for independent event replay.
 */
static inline __u32 policy_refined_signal_budget(struct preference_state *state, __u64 now,
						 struct refined_change *out, __u32 budget)
{
	if (!state->published_ns || now < state->published_ns ||
	    now - state->published_ns > AGENT_REFINED_MAX_OFFSET)
		return AGENT_REFINED_CONFLICT;
	if (state->candidate == WAKE_CANDIDATE_HOOK_CONTINUATION) {
		if (__sync_val_compare_and_swap(&state->activation_ns, 0, now))
			return 0;
		*out = (struct refined_change){.activation_ns = now, .revision = 1,
					      .remaining_after = AGENT_REFINED_UNLIMITED};
		return POLICY_ACTIVATE;
	}
	if (state->candidate != WAKE_CANDIDATE_MODEL_TCP)
		return 0;
	__u64 word = POLICY_LOAD(state->refined_word);
	for (unsigned int attempts = 0; attempts < 32; attempts++) {
		__u32 previous = (word >> AGENT_REFINED_BALANCE_BITS) & AGENT_REFINED_MAX_REVISION;
		__u32 balance = word & AGENT_REFINED_BALANCE_MASK;
		__u64 last_offset = word >> 27;
		__u64 offset = now - state->published_ns;
		/* A preempted producer can resume after another CPU already saw
		 * this lease expire. Resample the clock before reopening it.
		 */
		if (previous == AGENT_REFINED_MAX_REVISION ||
		    (balance == AGENT_REFINED_EXPIRED && offset < last_offset + AGENT_REFINED_TTL_NS))
			return AGENT_REFINED_CONFLICT;
		if (offset < last_offset)
			offset = last_offset;
		__u32 revision = previous + 1;
		__u64 next = (offset << 27) | ((__u64)revision << AGENT_REFINED_BALANCE_BITS) | budget;
		__u64 prior = __sync_val_compare_and_swap(&state->refined_word, word, next);
		if (prior == word) {
			*out = (struct refined_change){.activation_ns = state->published_ns + offset,
				.revision = revision, .remaining_before = balance == AGENT_REFINED_EXPIRED ? 0 : balance,
				.remaining_after = budget};
			return previous ? POLICY_REFRESH : POLICY_ACTIVATE;
		}
		word = prior;
	}
	return AGENT_REFINED_CONFLICT;
}

static inline __u32 policy_refined_claim_budget(struct preference_state *state, __u64 now,
						struct refined_change *out, __u32 budget)
{
	if (state->candidate == WAKE_CANDIDATE_HOOK_CONTINUATION) {
		__u64 activation = POLICY_LOAD(state->activation_ns);
		if (!activation || now < activation)
			return 0;
		int expired = now - activation >= AGENT_REFINED_TTL_NS;
		__u32 count = POLICY_LOAD(state->admissions);
		for (unsigned int attempts = 0; attempts < 32; attempts++) {
			if (count & AGENT_POLICY_EXPIRED)
				return 0;
			if (count == AGENT_POLICY_EXPIRED - 1)
				return AGENT_REFINED_CONFLICT;
			__u32 next = expired ? count | AGENT_POLICY_EXPIRED : count + 1;
			__u32 prior = __sync_val_compare_and_swap(&state->admissions, count, next);
			if (prior == count) {
				*out = (struct refined_change){.activation_ns = activation, .revision = 1,
					.remaining_before = AGENT_REFINED_UNLIMITED,
					.remaining_after = expired ? 0 : AGENT_REFINED_UNLIMITED,
					.ordinal = expired ? count : next};
				return expired ? POLICY_EXPIRE : POLICY_ADMIT;
			}
			count = prior;
		}
		return AGENT_REFINED_CONFLICT;
	}
	if (state->candidate != WAKE_CANDIDATE_MODEL_TCP)
		return 0;
	__u64 word = POLICY_LOAD(state->refined_word);
	for (unsigned int attempts = 0; attempts < 32; attempts++) {
		__u32 balance = word & AGENT_REFINED_BALANCE_MASK;
		if (!balance || balance > budget)
			return 0;
		__u64 latest = state->published_ns + (word >> 27);
		if (now < latest)
			return 0;
		int expired = now - latest >= AGENT_REFINED_TTL_NS;
		__u32 next_balance = expired ? AGENT_REFINED_EXPIRED : balance - 1;
		__u64 next = (word & ~(__u64)AGENT_REFINED_BALANCE_MASK) | next_balance;
		__u64 prior = __sync_val_compare_and_swap(&state->refined_word, word, next);
		if (prior == word) {
			*out = (struct refined_change){.activation_ns = latest,
				.revision = (word >> AGENT_REFINED_BALANCE_BITS) & AGENT_REFINED_MAX_REVISION,
				.remaining_before = balance,
				.remaining_after = expired ? 0 : next_balance,
				.ordinal = budget - balance + !expired};
			return expired ? POLICY_EXPIRE : POLICY_ADMIT;
		}
		word = prior;
	}
	return AGENT_REFINED_CONFLICT;
}

static inline struct refined_change policy_refined_status(struct preference_state *state)
{
	struct refined_change status = {};
	if (state->candidate == WAKE_CANDIDATE_MODEL_TCP) {
		__u64 word = POLICY_LOAD(state->refined_word);
		status.revision = (word >> AGENT_REFINED_BALANCE_BITS) & AGENT_REFINED_MAX_REVISION;
		if (status.revision) {
			status.activation_ns = state->published_ns + (word >> 27);
			__u32 balance = word & AGENT_REFINED_BALANCE_MASK;
			status.remaining_after = balance == AGENT_REFINED_EXPIRED ? 0 : balance;
		}
	} else {
		status.activation_ns = POLICY_LOAD(state->activation_ns);
		if (status.activation_ns) {
			status.revision = 1;
			status.remaining_after = POLICY_LOAD(state->admissions) & AGENT_POLICY_EXPIRED ?
				0 : AGENT_REFINED_UNLIMITED;
		}
	}
	status.remaining_before = status.remaining_after;
	return status;
}
#endif

/* Observation and eligibility use separate maps. Model observation can end
 * before the policy transition. Key: verified initial-namespace Codex TGID.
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
	__u32 boosted; /* actual DSQ admission of this paired wake enqueue */
	__u32 reserved;
};

_Static_assert(sizeof(struct runtime_window) == 56, "runtime window ABI");
_Static_assert(sizeof(struct runtime_trace) == 96, "runtime trace ABI");
_Static_assert(sizeof(struct preference_state) == 64, "preference epoch ABI");
_Static_assert(sizeof(struct policy_event) == 88, "policy trace ABI");

/* Bin 64 includes every depth >=64; the maxima always hold exact depths. */
#define QUEUE_DEPTH_LAST_BIN 64
#define QUEUE_DEPTH_TIMING_STRIDE 64
struct depth_pair {
	__u64 normal[QUEUE_DEPTH_LAST_BIN + 1];
	__u64 preferred[QUEUE_DEPTH_LAST_BIN + 1];
	__u32 normal_max, preferred_max;
};
struct dispatch_depths {
	struct depth_pair all, both;
	__u64 samples, both_nonempty, read_errors;
	__u64 timed_samples, elapsed_ns, max_elapsed_ns;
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
	STAT_RUNTIME_WAKE,
	STAT_RUNTIME_RUNNING,
	STAT_RUNTIME_TRACE_DROPPED,
	STAT_RUNTIME_BUDGET_EXHAUSTED,
	STAT_POLICY_ACTIVATIONS,
	STAT_POLICY_ADMISSIONS,
	STAT_POLICY_BUDGET,
	STAT_POLICY_EXPIRED,
	STAT_POLICY_EXIT,
	STAT_POLICY_DROPPED,
	STAT_POLICY_REFRESHES,
	STAT_POLICY_CONFLICTS,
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
	[STAT_POLICY_ACTIVATIONS] = "policy_activations",
	[STAT_POLICY_ADMISSIONS] = "policy_admissions",
	[STAT_POLICY_BUDGET] = "policy_budget",
	[STAT_POLICY_EXPIRED] = "policy_expired",
	[STAT_POLICY_EXIT] = "policy_exit",
	[STAT_POLICY_DROPPED] = "policy_dropped",
	[STAT_POLICY_REFRESHES] = "policy_refreshes",
	[STAT_POLICY_CONFLICTS] = "policy_conflicts",
};
#endif

#endif
