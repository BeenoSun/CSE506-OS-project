/* Compile against either header to compare the observable default-policy transitions. */
#define AGENT_POLICY_TEST
#include <stdio.h>
#include "agent_shared.h"

#ifdef ARCHIVED_ABI
#define SIGNAL(s, n, c) policy_refined_signal(s, n, c)
#define CLAIM(s, n, c) policy_refined_claim(s, n, c)
#else
#define SIGNAL(s, n, c) policy_refined_signal_budget(s, n, c, AGENT_REFINED_K)
#define CLAIM(s, n, c) policy_refined_claim_budget(s, n, c, AGENT_REFINED_K)
#endif

int main(void)
{
	const __u64 origin = 1ULL << 53;
	__u32 random = 50611;
	for (__u32 candidate = 1; candidate <= 2; candidate++) {
		for (unsigned int epoch = 0; epoch < 128; epoch++) {
			struct preference_state state = {.candidate = candidate, .published_ns = origin};
			__u64 now = origin + epoch;
			for (unsigned int i = 0; i < 256; i++) {
				random = 1664525U * random + 1013904223U;
				now += random & 0xfffff;
				if (!(random >> 27)) now += AGENT_REFINED_TTL_NS;
				struct refined_change change = {};
				__u32 kind = random >> 29 ? CLAIM(&state, now, &change) : SIGNAL(&state, now, &change);
				struct refined_change status = policy_refined_status(&state);
				printf("%u %u %llu %u %u %u %u %llu %u %u\n", candidate, kind,
				       (unsigned long long)change.activation_ns, change.revision, change.remaining_before,
				       change.remaining_after, change.ordinal, (unsigned long long)status.activation_ns,
				       status.revision, status.remaining_after);
			}
		}
	}
	return 0;
}
