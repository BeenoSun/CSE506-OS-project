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
extern s32 scx_bpf_dsq_nr_queued(u64 dsq_id) __ksym;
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
const volatile bool measure_queue_depths = false;
const volatile bool capture_wake_stacks = false;
const volatile bool classify_wakes = false;
const volatile __u32 real_policy = REAL_POLICY_OFF;
const volatile bool prefer_response = true;
const volatile bool prefer_request = true;
const volatile __u32 response_budget = AGENT_REFINED_K;
const volatile __u64 slice_ns = AGENT_SLICE_NS;
const volatile __u32 runtime_event_limit = AGENT_RUNTIME_MAX_EVENTS;

__u32 exit_kind;
__s64 exit_code;
char exit_reason[AGENT_EXIT_REASON_LEN];
__u64 runtime_sequence;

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

struct {
	__uint(type, BPF_MAP_TYPE_RINGBUF);
	__uint(max_entries, 1 << 20);
} events SEC(".maps");

/* A first-wakeup decision is associated with the actual task which will run.
 * Task storage preserves attribution across later signals-map replacement,
 * and the kernel destroys this state when the task exits.
 */
struct pending_run {
	__u64 event_id;
	__u64 enq_flags;
	__u32 phase;
	__u32 boosted;
	__u32 pending;
	__u32 reserved;
};

struct {
	__uint(type, BPF_MAP_TYPE_TASK_STORAGE);
	__uint(map_flags, BPF_F_NO_PREALLOC);
	__type(key, int);
	__type(value, struct pending_run);
} pending_runs SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(map_flags, BPF_F_NO_PREALLOC);
	__uint(max_entries, AGENT_MAX_SIGNALS);
	__type(key, __u32);
	__type(value, struct runtime_window);
} runtime_windows SEC(".maps");

/* Read the gate's single aligned generation once. All mutations are on a
 * separate, never-reused epoch, even when a boundary overlaps a callback.
 */
struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(map_flags, BPF_F_NO_PREALLOC);
	__uint(max_entries, AGENT_MAX_SIGNALS);
	__type(key, __u32);
	__type(value, __u64);
} preference_states SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(map_flags, BPF_F_NO_PREALLOC);
	__uint(max_entries, AGENT_POLICY_MAX_EPOCHS);
	__type(key, __u64);
	__type(value, struct preference_state);
} policy_epochs SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_RINGBUF);
	__uint(max_entries, 1 << 20);
} policy_events SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_RINGBUF);
	__uint(max_entries, 1 << 20);
} runtime_events SEC(".maps");

/* A stack ID is stable for this map's lifetime. Leave REUSE_STACKID off so
 * collisions report an errno and never silently replace a previously seen path.
 * Raw frames stay in this unpinned map for the privileged loader to symbolize.
 */
struct {
	__uint(type, BPF_MAP_TYPE_STACK_TRACE);
	__uint(key_size, sizeof(__u32));
	__uint(value_size, sizeof(__u64) * AGENT_WAKE_STACK_DEPTH);
	__uint(max_entries, AGENT_WAKE_STACK_ENTRIES);
	__uint(map_flags, BPF_F_RDONLY);
} wake_stacks SEC(".maps");

/* The privileged loader publishes classes for stack IDs it has already
 * seen in this attachment. Zero-initialized entries abstain on cold paths.
 */
struct {
	__uint(type, BPF_MAP_TYPE_ARRAY);
	__uint(max_entries, AGENT_WAKE_STACK_ENTRIES);
	__uint(map_flags, BPF_F_RDONLY_PROG);
	__type(key, __u32);
	__type(value, __u32);
} wake_classes SEC(".maps");

/* sched_waking metadata and an enqueue's pending first-running record are
 * separate, so a later map deletion does not erase an already captured pair.
 */
struct runtime_task_context {
	__u64 waking_window_id;
	__u64 waking_ns;
	__u32 waker_tgid;
	__u32 waker_tid;
	__u32 pending;
	__s32 wake_stack_id;
	__u64 wake_stack_done_ns;
	__u64 waker_start_ticks;
	__s32 waker_target_depth;
	__u32 wake_candidate;
	__u64 single_activation_ns;
	struct runtime_trace next;
};

struct {
	__uint(type, BPF_MAP_TYPE_TASK_STORAGE);
	__uint(map_flags, BPF_F_NO_PREALLOC);
	__type(key, int);
	__type(value, struct runtime_task_context);
} runtime_pending SEC(".maps");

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

/* Dispatch is serialized on a CPU. Each CPU only updates its own histograms,
 * which the loader reads once after detach. No shared cache line or ring row
 * is needed per dispatch. */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, struct dispatch_depths);
} queue_depth_hist SEC(".maps");

static __always_inline void increment_depth_bin(__u64 *bins, __u32 depth)
{
	_Static_assert(QUEUE_DEPTH_LAST_BIN && !(QUEUE_DEPTH_LAST_BIN & (QUEUE_DEPTH_LAST_BIN - 1)),
		       "queue depth overflow index must be a power of two");
	if (depth >= QUEUE_DEPTH_LAST_BIN) {
		bins[QUEUE_DEPTH_LAST_BIN]++;
	} else {
		/* Keep a full-width mask visible to the BPF verifier after the kfunc return. */
		__u64 bin = depth;
		barrier_var(bin);
		bins[bin & (QUEUE_DEPTH_LAST_BIN - 1)]++;
	}
}

static __always_inline void add_depth_pair(struct depth_pair *pair, __u32 normal, __u32 preferred)
{
	increment_depth_bin(pair->normal, normal);
	increment_depth_bin(pair->preferred, preferred);
	if (normal > pair->normal_max) pair->normal_max = normal;
	if (preferred > pair->preferred_max) pair->preferred_max = preferred;
}

static __always_inline void sample_dispatch_depths(void)
{
	__u32 zero = 0;
	struct dispatch_depths *depths = bpf_map_lookup_elem(&queue_depth_hist, &zero);
	if (!depths) return;
	__u64 dispatch_no = depths->samples + depths->read_errors;
	bool timed = dispatch_no % QUEUE_DEPTH_TIMING_STRIDE == 0;
	__u64 start_ns = timed ? bpf_ktime_get_ns() : 0;
	/* The two lockless observations are adjacent, not an atomic snapshot.
	 * Their order and the dispatch policy are identical across treatments. */
	s32 normal = scx_bpf_dsq_nr_queued(NORMAL_DSQ);
	s32 preferred = scx_bpf_dsq_nr_queued(BOOST_DSQ);
	if (normal < 0 || preferred < 0) {
		depths->read_errors++;
	} else {
		depths->samples++;
		add_depth_pair(&depths->all, normal, preferred);
		if (normal && preferred) {
			depths->both_nonempty++;
			add_depth_pair(&depths->both, normal, preferred);
		}
	}
	if (timed) {
		__u64 elapsed = bpf_ktime_get_ns() - start_ns;
		depths->timed_samples++;
		depths->elapsed_ns += elapsed;
		if (elapsed > depths->max_elapsed_ns)
			depths->max_elapsed_ns = elapsed;
	}
}

static __always_inline void stat_inc(__u32 index)
{
	__u64 *count = bpf_map_lookup_elem(&stats, &index);

	if (count)
		__sync_fetch_and_add(count, 1);
}

static __always_inline __u64 process_start_ticks(struct task_struct *p)
{
	__u64 hz = user_hz;
	if (!hz || hz > NSEC_PER_SEC)
		return 0;
	return BPF_CORE_READ(p, group_leader, start_boottime) / (NSEC_PER_SEC / hz);
}

static __always_inline bool runtime_identity_matches(struct task_struct *p,
						       struct runtime_window *window,
						       __u64 now)
{
	if (now < window->published_ns ||
	    now >= window->deadline_ns || window->deadline_ns < window->published_ns ||
	    window->deadline_ns - window->published_ns > AGENT_RUNTIME_WINDOW_NS)
		return false;
	return window->start_ticks && process_start_ticks(p) == window->start_ticks;
}

static __always_inline struct preference_state *current_policy_epoch(struct task_struct *p)
{
	__u32 tgid = p->tgid;
	__u64 *gate = bpf_map_lookup_elem(&preference_states, &tgid);
	if (!gate)
		return NULL;
	__u64 id = POLICY_LOAD(*gate);
	struct preference_state *state = bpf_map_lookup_elem(&policy_epochs, &id);
	if (!state || !policy_owner_matches(state, id, tgid, process_start_ticks(p)))
		return NULL;
	return state;
}

static __always_inline void emit_policy_change(struct task_struct *p, struct preference_state *state,
					       __u32 kind, const struct refined_change *change, __u64 now,
					       __u64 waking_ns, __u64 flags, __u64 signal_ns)
{
	struct policy_event *event = bpf_ringbuf_reserve(&policy_events, sizeof(*event), 0);
	if (!event) {
		stat_inc(STAT_POLICY_DROPPED);
		return;
	}
	*event = (struct policy_event){
		.window_id = state->window_id, .start_ticks = state->start_ticks,
		.activation_ns = change->activation_ns, .ts_ns = now, .waking_ns = waking_ns,
		.enq_flags = flags, .tgid = p->tgid, .tid = p->pid, .kind = kind,
		.candidate = state->candidate, .ordinal = change->ordinal, .revision = change->revision,
		.remaining_before = change->remaining_before, .remaining_after = change->remaining_after,
		.signal_ns = signal_ns,
	};
	bpf_ringbuf_submit(event, 0);
}

static __always_inline void emit_policy_event(struct task_struct *p, struct preference_state *state,
					      __u32 kind, __u32 ordinal, __u64 activation_ns,
					      __u64 now, __u64 waking_ns, __u64 flags)
{
	struct refined_change change = {.ordinal = ordinal, .activation_ns = activation_ns};
	emit_policy_change(p, state, kind, &change, now, waking_ns, flags, 0);
}

static __always_inline void activate_policy(struct task_struct *p, struct runtime_window *window,
					    struct runtime_task_context *context)
{
	struct preference_state *state = current_policy_epoch(p);
	__u32 candidate = context->wake_candidate;
	if (!state || (candidate == WAKE_CANDIDATE_HOOK_CONTINUATION &&
	    (context->waker_tgid != state->opener_pid || !context->waker_start_ticks ||
	     context->waker_start_ticks != state->opener_start_ticks)))
		return;
	__u64 now = bpf_ktime_get_ns();
	if (!policy_epoch_matches(state, context->waking_window_id, window->start_ticks, candidate))
		return;
	if (real_policy == REAL_POLICY_REFINED) {
		if ((candidate == WAKE_CANDIDATE_MODEL_TCP && !prefer_response) ||
		    (candidate == WAKE_CANDIDATE_HOOK_CONTINUATION && !prefer_request))
			return;
		struct refined_change change;
		__u32 kind = policy_refined_signal_budget(state, now, &change, response_budget);
		if (kind == AGENT_REFINED_CONFLICT) {
			now = bpf_ktime_get_ns();
			kind = policy_refined_signal_budget(state, now, &change, response_budget);
		}
		if (kind == AGENT_REFINED_CONFLICT) {
			stat_inc(STAT_POLICY_CONFLICTS);
			return;
		}
		if (!kind)
			return;
		stat_inc(kind == POLICY_REFRESH ? STAT_POLICY_REFRESHES : STAT_POLICY_ACTIVATIONS);
		emit_policy_change(p, state, kind, &change, bpf_ktime_get_ns(), context->waking_ns, 0, now);
		return;
	}
	if (real_policy == REAL_POLICY_SINGLE) {
		context->single_activation_ns = now;
	} else if (real_policy != REAL_POLICY_PROCESS ||
		   !policy_activate_process(state, context->waking_window_id, window->start_ticks, candidate, now)) {
		return;
	}
	stat_inc(STAT_POLICY_ACTIVATIONS);
	emit_policy_event(p, state, POLICY_ACTIVATE, 0, now, now, context->waking_ns, 0);
}

/* Kernel group_dead covers the last live thread, even when the leader exited
 * earlier. The TGID cannot be reused while this last thread is in do_exit().
 */
SEC("tp_btf/sched_process_exit")
int BPF_PROG(policy_process_exit, struct task_struct *p, bool group_dead)
{
	if (!group_dead || real_policy == REAL_POLICY_OFF)
		return 0;
	__u32 tgid = p->tgid;
	struct preference_state *state = current_policy_epoch(p);
	if (state) {
		stat_inc(STAT_POLICY_EXIT);
		if (real_policy == REAL_POLICY_REFINED) {
			struct refined_change change = policy_refined_status(state);
			emit_policy_change(p, state, POLICY_EXIT, &change, bpf_ktime_get_ns(), 0, 0, 0);
		} else {
			emit_policy_event(p, state, POLICY_EXIT, state->admissions & ~AGENT_POLICY_EXPIRED,
					  state->activation_ns, bpf_ktime_get_ns(), 0, 0);
		}
		bpf_map_delete_elem(&preference_states, &tgid);
	}
	return 0;
}

static __always_inline void emit_runtime_trace(struct runtime_trace *record,
					       __u32 type)
{
	struct runtime_trace *trace = bpf_ringbuf_reserve(&runtime_events, sizeof(*trace), 0);

	if (!trace) {
		stat_inc(STAT_RUNTIME_TRACE_DROPPED);
		return;
	}
	*trace = *record;
	trace->type = type;
	trace->ts_ns = bpf_ktime_get_ns();
	bpf_ringbuf_submit(trace, 0);
}

/* Compare process lifetimes through live task pointers. Record only the
 * relationship to the target, including when the target's own thread wakes
 * a peer. A reparented or deeper descendant can legitimately return -1.
 */
static __always_inline __s32 waker_target_depth(struct task_struct *leader,
						struct task_struct *target)
{
#pragma unroll
	for (int depth = 0; depth <= AGENT_WAKE_ANCESTOR_LIMIT; depth++) {
		if (!leader)
			break;
		if (leader == target)
			return depth;
		if (depth == AGENT_WAKE_ANCESTOR_LIMIT || leader->tgid <= 1)
			break;
		struct task_struct *parent = leader->real_parent;
		if (!parent)
			break;
		leader = parent->group_leader;
	}
	return -1;
}

static __always_inline __u32 match_wake_candidate(const struct runtime_window *window,
						  const struct runtime_task_context *context)
{
	__u32 id = context->wake_stack_id;
	const __u32 *class;

	/* Negative helper errors also compare out of range as unsigned IDs. */
	if (id >= AGENT_WAKE_STACK_ENTRIES)
		return WAKE_CANDIDATE_NONE;
	class = bpf_map_lookup_elem(&wake_classes, &id);
	if (!class)
		return WAKE_CANDIDATE_NONE;
	if (window->phase == RUNTIME_PHASE_MODEL && *class == WAKE_CLASS_TCP_READABLE_EPOLL)
		return WAKE_CANDIDATE_MODEL_TCP;
	if (window->phase == RUNTIME_PHASE_CONTINUATION && *class == WAKE_CLASS_EXIT_PIPE_EPOLL &&
	    context->waker_tgid == window->opener_pid && context->waker_start_ticks &&
	    context->waker_start_ticks == window->opener_start_ticks)
		return WAKE_CANDIDATE_HOOK_CONTINUATION;
	return WAKE_CANDIDATE_NONE;
}

/* Explicitly attached by the loader. This observes kernel wake context only;
 * it does not decide that a complete response or request continuation is ready.
 */
SEC("tp_btf/sched_waking")
int BPF_PROG(runtime_waking, struct task_struct *p)
{
	__u32 tgid = p->tgid;
	struct runtime_window *window = bpf_map_lookup_elem(&runtime_windows, &tgid);
	struct runtime_window snapshot;
	struct runtime_task_context *context;
	__u64 now = bpf_ktime_get_ns(), waker;

	if (!window)
		return 0;
	snapshot = *(const volatile struct runtime_window *)window;
	if (!runtime_identity_matches(p, &snapshot, now) ||
	    (real_policy == REAL_POLICY_OFF && snapshot.observed >= AGENT_RUNTIME_MAX_EVENTS))
		return 0;
	context = bpf_task_storage_get(&runtime_pending, p, 0,
				       BPF_LOCAL_STORAGE_GET_F_CREATE);
	if (!context) {
		stat_inc(STAT_RUNTIME_TRACE_DROPPED);
		return 0;
	}
	waker = bpf_get_current_pid_tgid();
	context->waking_window_id = snapshot.window_id;
	context->waking_ns = now;
	context->waker_tgid = waker >> 32;
	context->waker_tid = (__u32)waker;
	context->single_activation_ns = 0;
	if (capture_wake_stacks) {
		struct task_struct *current = bpf_get_current_task_btf();
		struct task_struct *leader = current->group_leader;
		__u64 hz = user_hz;
		context->waker_start_ticks = leader && hz && hz <= NSEC_PER_SEC ?
			leader->start_boottime / (NSEC_PER_SEC / hz) : 0;
		context->waker_target_depth = waker_target_depth(leader, p->group_leader);
		context->wake_stack_id = bpf_get_stackid(ctx, &wake_stacks, 0);
		context->wake_candidate = classify_wakes ?
			match_wake_candidate(&snapshot, context) : WAKE_CANDIDATE_NONE;
		if (real_policy != REAL_POLICY_OFF && context->wake_candidate)
			activate_policy(p, &snapshot, context);
		context->wake_stack_done_ns = bpf_ktime_get_ns();
	}
	return 0;
}

static __always_inline void observe_runtime_enqueue(struct task_struct *p, __u64 flags, bool boosted)
{
	__u32 tgid = p->tgid;
	struct runtime_window *window;
	struct runtime_task_context *context;
	__u32 index;
	__u64 now;

	if (!(flags & SCX_ENQ_WAKEUP))
		return;
	window = bpf_map_lookup_elem(&runtime_windows, &tgid);
	now = bpf_ktime_get_ns();
	if (!window || !runtime_identity_matches(p, window, now))
		return;
	index = __sync_fetch_and_add(&window->observed, 1);
	if (index >= runtime_event_limit) {
		stat_inc(STAT_RUNTIME_BUDGET_EXHAUSTED);
		return;
	}
	stat_inc(STAT_RUNTIME_WAKE);
	context = bpf_task_storage_get(&runtime_pending, p, 0,
				       BPF_LOCAL_STORAGE_GET_F_CREATE);
	if (!context) {
		stat_inc(STAT_RUNTIME_TRACE_DROPPED);
		return;
	}
	/* No valid sched_waking record means provenance is incomplete, even if
	 * enqueue/running can still be observed. Never invent a waker identity.
	 */
	if (context->waking_window_id != window->window_id ||
	    context->waking_ns < window->published_ns || context->waking_ns > now) {
		context->waking_ns = 0;
		context->waker_tgid = 0;
		context->waker_tid = 0;
		context->wake_stack_id = AGENT_WAKE_STACK_NONE;
		context->wake_stack_done_ns = 0;
		context->waker_start_ticks = 0;
		context->waker_target_depth = -1;
		context->wake_candidate = WAKE_CANDIDATE_NONE;
		stat_inc(STAT_RUNTIME_TRACE_DROPPED);
	}
	if (context->pending)
		stat_inc(STAT_RUNTIME_TRACE_DROPPED);
	context->next = (struct runtime_trace){
		.window_id = window->window_id,
		.seq = __sync_fetch_and_add(&runtime_sequence, 1) + 1,
		.waking_ns = context->waking_ns,
		.tgid = tgid,
		.tid = p->pid,
		.waker_tgid = context->waker_tgid,
		.waker_tid = context->waker_tid,
		.wake_stack_id = capture_wake_stacks ? context->wake_stack_id : AGENT_WAKE_STACK_NONE,
		.wake_stack_done_ns = capture_wake_stacks ? context->wake_stack_done_ns : 0,
		.waker_start_ticks = capture_wake_stacks ? context->waker_start_ticks : 0,
		.waker_target_depth = capture_wake_stacks ? context->waker_target_depth : -1,
		.wake_candidate = context->wake_candidate,
		.boosted = boosted,
		.enq_flags = flags,
	};
	/* Consume the wake context. A missing future tracepoint observation must
	 * not silently reuse this wake's timestamp or waker identity.
	 */
	context->waking_window_id = 0;
	context->waking_ns = 0;
	context->waker_tgid = 0;
	context->waker_tid = 0;
	context->wake_candidate = WAKE_CANDIDATE_NONE;
	context->pending = 1;
	emit_runtime_trace(&context->next, RUNTIME_TRACE_ENQUEUE);
}

static __always_inline void observe_runtime_running(struct task_struct *p)
{
	struct runtime_task_context *context = bpf_task_storage_get(&runtime_pending, p, 0, 0);

	if (!context || !context->pending)
		return;
	context->pending = 0;
	stat_inc(STAT_RUNTIME_RUNNING);
	emit_runtime_trace(&context->next, RUNTIME_TRACE_RUNNING);
}

static __always_inline bool admit_real_task(struct task_struct *p, __u64 flags)
{
	__u32 tgid = p->tgid, ordinal = 0;
	struct preference_state *state = current_policy_epoch(p);
	struct runtime_task_context *context;
	__u64 activation, waking_ns = 0;
	__u32 kind;

	if (!state)
		return false;
	context = bpf_task_storage_get(&runtime_pending, p, 0, 0);
	if ((flags & SCX_ENQ_WAKEUP) && context && context->waking_window_id == state->window_id)
		waking_ns = context->waking_ns;

	__u64 now = bpf_ktime_get_ns();
	if (real_policy == REAL_POLICY_REFINED) {
		struct refined_change change;
		kind = policy_refined_claim_budget(state, now, &change, response_budget);
		if (kind == AGENT_REFINED_CONFLICT) {
			stat_inc(STAT_POLICY_CONFLICTS);
			return false;
		}
		if (!kind)
			return false;
		stat_inc(kind == POLICY_EXPIRE ? STAT_POLICY_EXPIRED : STAT_POLICY_ADMISSIONS);
		emit_policy_change(p, state, kind, &change, now, waking_ns, flags, 0);
		if (kind == POLICY_ADMIT && !change.remaining_after) {
			stat_inc(STAT_POLICY_BUDGET);
			emit_policy_change(p, state, POLICY_BUDGET, &change, now, waking_ns, flags, 0);
		}
		return kind == POLICY_ADMIT;
	}
	if (real_policy == REAL_POLICY_SINGLE) {
		if (!context || !context->single_activation_ns)
			return false;
		activation = context->single_activation_ns;
		context->single_activation_ns = 0; /* spend or discard on this exact TID's enqueue */
		struct runtime_window *window = bpf_map_lookup_elem(&runtime_windows, &tgid);
		if (!waking_ns || !window || window->window_id != context->waking_window_id ||
		    now >= window->deadline_ns ||
		    !policy_single_matches(state, window->window_id, window->start_ticks,
					   context->wake_candidate, activation, now))
			return false;
		ordinal = 1;
	} else if (real_policy == REAL_POLICY_PROCESS) {
		kind = policy_claim_process(state, now, &ordinal);
		/* A different CPU can activate between the epoch lookup and this
		 * claim. After a successful CAS its timestamp is immutable.
		 */
		activation = state->activation_ns;
		if (kind == POLICY_EXPIRE) {
			stat_inc(STAT_POLICY_EXPIRED);
			emit_policy_event(p, state, kind, ordinal, activation, now, waking_ns, flags);
		}
		if (kind != POLICY_ADMIT)
			return false;
	} else {
		return false;
	}
	stat_inc(STAT_POLICY_ADMISSIONS);
	emit_policy_event(p, state, POLICY_ADMIT, ordinal, activation, now, waking_ns, flags);
	if (real_policy == REAL_POLICY_PROCESS && ordinal == AGENT_POLICY_MAX_ADMISSIONS) {
		stat_inc(STAT_POLICY_BUDGET);
		emit_policy_event(p, state, POLICY_BUDGET, ordinal, activation, now, waking_ns, flags);
	}
	return true;
}

static __always_inline void emit_trace(struct task_struct *p, __u64 event_id,
				       __u32 phase, __u32 type, __u64 flags,
				       bool boosted)
{
	struct agent_trace *trace = bpf_ringbuf_reserve(&events, sizeof(*trace), 0);

	if (!trace) {
		stat_inc(STAT_TRACE_DROPPED);
		return;
	}
	trace->event_id = event_id;
	trace->ts_ns = bpf_ktime_get_ns();
	trace->tgid = p->tgid;
	trace->tid = p->pid;
	trace->type = type;
	trace->phase = phase;
	trace->enq_flags = flags;
	trace->boosted = boosted;
	trace->reserved = 0;
	bpf_ringbuf_submit(trace, 0);
}

/* Observe and classify only the first wakeup after a producer publishes an
 * event. A time-slice requeue never spends the credit. The controller cannot
 * identify a real response from wakeup flags alone: correct producer timing
 * and the designated blocked reader are explicit experiment preconditions.
 */
static __always_inline bool classify_event(struct task_struct *p, __u64 enq_flags)
{
	__u32 tgid = p->tgid;
	struct agent_signal *signal;
	struct pending_run *pending;
	__u64 start_ns, ticks_per_second;
	__u32 phase;
	bool boost = false;

	signal = bpf_map_lookup_elem(&signals, &tgid);
	if (!signal)
		return false;
	phase = signal->phase;
	if (phase != AGENT_REQUEST_READY && phase != AGENT_RESPONSE_READY)
		return false;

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
	if (!(enq_flags & SCX_ENQ_WAKEUP)) {
		stat_inc(STAT_NONWAKE);
		return false;
	}
	if (__sync_val_compare_and_swap(&signal->observed, 0, 1) != 0) {
		stat_inc(STAT_NO_CREDIT);
		return false;
	}
	stat_inc(STAT_WAKE_OBSERVED);
	if (bpf_ktime_get_ns() >= signal->deadline_ns) {
		stat_inc(STAT_EXPIRED);
	} else if (boosts_enabled) {
		if (__sync_val_compare_and_swap(&signal->credit, 1, 0) == 1) {
			boost = true;
			stat_inc(phase == AGENT_REQUEST_READY ?
				 STAT_BOOST_REQUEST_READY : STAT_BOOST_RESPONSE_READY);
		} else {
			stat_inc(STAT_NO_CREDIT);
		}
	}
	pending = bpf_task_storage_get(&pending_runs, p, 0,
				       BPF_LOCAL_STORAGE_GET_F_CREATE);
	if (pending) {
		pending->event_id = signal->event_id;
		pending->enq_flags = enq_flags;
		pending->phase = phase;
		pending->boosted = boost;
		pending->pending = 1;
	} else {
		/* The scheduling decision remains valid, but evidence is incomplete. */
		stat_inc(STAT_TRACE_DROPPED);
	}
	emit_trace(p, signal->event_id, phase, AGENT_TRACE_ENQUEUE, enq_flags, boost);
	return boost;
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
	boost = real_policy != REAL_POLICY_OFF && admit_real_task(p, enq_flags);
	if (!boost && (real_policy == REAL_POLICY_OFF || boosts_enabled))
		boost = classify_event(p, enq_flags);
	observe_runtime_enqueue(p, enq_flags, boost);
	if (!boost)
		stat_inc(STAT_NORMAL_ENQUEUE);
	scx_bpf_dsq_insert(p, boost ? BOOST_DSQ : NORMAL_DSQ,
			   slice_ns, enq_flags);
}

void STRUCT_OPS(agent_dispatch, s32 cpu, struct task_struct *prev)
{
	__u32 zero = 0;
	__u32 *due = bpf_map_lookup_elem(&normal_due, &zero);

	stat_inc(STAT_DISPATCH);
	if (measure_queue_depths)
		sample_dispatch_depths();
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
	struct pending_run *pending;

	stat_inc(STAT_RUNNING);
	observe_runtime_running(p);
	pending = bpf_task_storage_get(&pending_runs, p, 0, 0);
	if (!pending || !pending->pending)
		return;
	pending->pending = 0;
	emit_trace(p, pending->event_id, pending->phase, AGENT_TRACE_RUNNING,
		   pending->enq_flags, pending->boosted);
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
