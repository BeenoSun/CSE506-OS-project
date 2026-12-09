/* Exercise the BPF lookup with native task structs and two in-memory maps. */
#define BPF_NO_PRESERVE_ACCESS_INDEX
#pragma clang diagnostic ignored "-Wmissing-declarations"
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_core_read.h>
#include <assert.h>

static void *fixture_lookup(const void *map, const void *key);
#define bpf_map_lookup_elem fixture_lookup
#undef BPF_CORE_READ
#define BPF_CORE_READ(p, member, field) ((p)->member->field)
#include "../src/scx_agent.bpf.c"

/* Unique epoch IDs are retained until detach. Only the TGID gate is recycled. */
static struct preference_state slots[4];
static __u64 gate_id, recycle_during_gate_lookup, publish_during_epoch_lookup;
static __u32 gate_tgid;

static void *fixture_lookup(const void *map, const void *key)
{
	if (map == (const void *)&preference_states) {
		if (*(const __u32 *)key != gate_tgid)
			return NULL;
		if (recycle_during_gate_lookup)
			gate_id = recycle_during_gate_lookup;
		return &gate_id;
	}
	assert(map == (const void *)&policy_epochs);
	/* Deterministic turnover between reading the gate and resolving the slot. */
	if (publish_during_epoch_lookup)
		gate_id = publish_during_epoch_lookup;
	for (unsigned int i = 0; i < sizeof(slots) / sizeof(slots[0]); i++)
		if (slots[i].window_id == *(const __u64 *)key)
			return &slots[i];
	return NULL;
}

int main(void)
{
	struct task_struct leader = {}, sibling = {};
	leader.tgid = sibling.tgid = gate_tgid = 42;
	leader.pid = 42;
	sibling.pid = 43;
	leader.group_leader = sibling.group_leader = &leader;
	leader.start_boottime = 10000000000ULL; /* 1,000 ticks at the loader's default HZ. */

	slots[0] = (struct preference_state){ .window_id = 10, .tgid = 42, .start_ticks = 1000,
		.candidate = WAKE_CANDIDATE_MODEL_TCP, .activation_ns = 100 };
	slots[1] = (struct preference_state){ .window_id = 11, .tgid = 42, .start_ticks = 1000,
		.candidate = WAKE_CANDIDATE_MODEL_TCP, .activation_ns = 110 };
	slots[2] = (struct preference_state){ .window_id = 12, .tgid = 77, .start_ticks = 1000,
		.candidate = WAKE_CANDIDATE_MODEL_TCP, .activation_ns = 115 };
	slots[3] = (struct preference_state){ .window_id = 13, .tgid = 42, .start_ticks = 2000,
		.candidate = WAKE_CANDIDATE_MODEL_TCP, .activation_ns = 119 };
	for (unsigned int i = 0; i < sizeof(slots) / sizeof(slots[0]); i++)
		slots[i].published_ns = 1;
	gate_id = 10;
	publish_during_epoch_lookup = 11;
	struct preference_state *retained = current_policy_epoch(&sibling);
	assert(gate_id == 11 && retained == &slots[0]);
	__u32 ordinal = 0;
	assert(policy_claim_process(retained, 120, &ordinal) == POLICY_ADMIT);
	assert(ordinal == 1 && slots[0].admissions == 1 && slots[1].admissions == 0);
	assert(!policy_single_matches(current_policy_epoch(&sibling), 10, 1000,
				      WAKE_CANDIDATE_MODEL_TCP, 100, 120));

	/* A reader of the mutable gate can observe a new owner's ID on reuse. */
	publish_during_epoch_lookup = 0;
	recycle_during_gate_lookup = 12;
	assert(current_policy_epoch(&sibling) == NULL);
	recycle_during_gate_lookup = 13;
	assert(current_policy_epoch(&sibling) == NULL);
	assert(policy_claim_process(retained, 121, &ordinal) == POLICY_ADMIT);
	assert(slots[0].admissions == 2 && slots[1].admissions == 0);
	assert(slots[2].admissions == 0 && slots[3].admissions == 0);

	recycle_during_gate_lookup = 0;
	leader.start_boottime = 20000000000ULL;
	assert(current_policy_epoch(&sibling) == &slots[3]);
	assert(policy_claim_process(current_policy_epoch(&sibling), 122, &ordinal) == POLICY_ADMIT);
	assert(ordinal == 1 && slots[3].admissions == 1);

	/* A late refresh and debit cannot touch the successor's separate burst word. */
	struct refined_change change = {};
	assert(policy_refined_signal_budget(retained, 130, &change, AGENT_REFINED_K) == POLICY_ACTIVATE);
	assert(policy_refined_signal_budget(retained, 131, &change, AGENT_REFINED_K) == POLICY_REFRESH);
	assert(policy_refined_claim_budget(retained, 132, &change, AGENT_REFINED_K) == POLICY_ADMIT);
	assert(!policy_refined_claim_budget(current_policy_epoch(&sibling), 133, &change, AGENT_REFINED_K));
	assert(policy_refined_signal_budget(current_policy_epoch(&sibling), 134, &change, AGENT_REFINED_K) == POLICY_ACTIVATE);
	assert(change.revision == 1);
	assert(policy_refined_claim_budget(current_policy_epoch(&sibling), 135, &change, AGENT_REFINED_K) == POLICY_ADMIT);
	assert(change.revision == 1 && change.ordinal == 1);
	return 0;
}
