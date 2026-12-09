/* Exercise production burst/continuation atomics using deterministic timestamps. */
#define AGENT_POLICY_TEST
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <string.h>
#include "../src/agent_shared.h"

/* Use a long-running host clock so absolute timestamps do not fit in 32-bit µs. */
static unsigned int budget = AGENT_REFINED_K;
static const __u64 origin = 1ULL << 53;

static struct preference_state epoch(__u32 candidate)
{
	return (struct preference_state){
		.tgid = 42, .start_ticks = 700, .window_id = 13,
		.published_ns = origin, .candidate = candidate,
	};
}

static void burst(void)
{
	struct preference_state state = epoch(WAKE_CANDIDATE_MODEL_TCP);
	struct refined_change c = {};
	__u64 first = origin + 100, latest = first + AGENT_REFINED_TTL_NS / 2;
	assert(!policy_refined_claim_budget(&state, first, &c, budget));
	assert(policy_refined_signal_budget(&state, origin - 1, &c, budget) == AGENT_REFINED_CONFLICT);
	assert(policy_refined_signal_budget(&state, first, &c, budget) == POLICY_ACTIVATE);
	unsigned int k = c.remaining_after;
	assert(k == budget && c.revision == 1);
	assert(policy_refined_claim_budget(&state, first + 1, &c, budget) == POLICY_ADMIT && c.ordinal == 1);
	assert(policy_refined_signal_budget(&state, latest, &c, budget) == POLICY_REFRESH);
	assert(c.remaining_before == k - 1 && c.remaining_after == k && c.revision == 2);
	/* A delayed CPU still gets a reset, while the later signal's deadline survives. */
	assert(policy_refined_claim_budget(&state, latest + 1, &c, budget) == POLICY_ADMIT);
	assert(policy_refined_signal_budget(&state, latest - 1, &c, budget) == POLICY_REFRESH);
	assert(c.activation_ns == latest && c.revision == 3);
	for (unsigned int i = 1; i <= k; i++) {
		assert(policy_refined_claim_budget(&state, first + AGENT_REFINED_TTL_NS + i, &c, budget) == POLICY_ADMIT);
		assert(c.revision == 3 && c.ordinal == i && c.remaining_after == k - i);
	}
	assert(!policy_refined_claim_budget(&state, first + AGENT_REFINED_TTL_NS + k + 1, &c, budget));
	assert(policy_refined_signal_budget(&state, latest + 100, &c, budget) == POLICY_REFRESH);
	assert(c.remaining_before == 0 && c.remaining_after == k && c.revision == 4);
	latest += 100;
	assert(policy_refined_claim_budget(&state, latest + AGENT_REFINED_TTL_NS - 1, &c, budget) == POLICY_ADMIT);
	assert(policy_refined_claim_budget(&state, latest + AGENT_REFINED_TTL_NS, &c, budget) == POLICY_EXPIRE);
	assert(!policy_refined_claim_budget(&state, latest + AGENT_REFINED_TTL_NS + 1, &c, budget));
	assert(policy_refined_signal_budget(&state, latest - 1, &c, budget) == AGENT_REFINED_CONFLICT);
	assert(!policy_refined_claim_budget(&state, latest + 10, &c, budget));
	latest += AGENT_REFINED_TTL_NS + 2;
	assert(policy_refined_signal_budget(&state, latest, &c, budget) == POLICY_REFRESH);
	assert(c.revision == 5 && c.remaining_after == k);
	assert(policy_refined_claim_budget(&state, latest + 1, &c, budget) == POLICY_ADMIT && c.ordinal == 1);
	assert(policy_refined_signal_budget(&state, latest, &c, budget) == POLICY_REFRESH);
	assert(c.revision == 6 && c.activation_ns == latest && c.remaining_after == k);
}

static void continuation(void)
{
	struct preference_state state = epoch(WAKE_CANDIDATE_HOOK_CONTINUATION);
	struct refined_change c = {};
	__u64 first = origin + 100;
	assert(policy_refined_signal_budget(&state, first, &c, budget) == POLICY_ACTIVATE);
	assert(c.remaining_after == AGENT_REFINED_UNLIMITED);
	for (unsigned int ordinal = 1; ordinal <= 1000; ordinal++) {
		assert(policy_refined_claim_budget(&state, first + ordinal, &c, budget) == POLICY_ADMIT);
		assert(c.ordinal == ordinal && c.activation_ns == first);
		assert(c.remaining_after == AGENT_REFINED_UNLIMITED);
	}
	assert(!policy_refined_signal_budget(&state, first + AGENT_REFINED_TTL_NS / 2, &c, budget));
	assert(policy_refined_claim_budget(&state, first + AGENT_REFINED_TTL_NS - 1, &c, budget) == POLICY_ADMIT);
	assert(policy_refined_claim_budget(&state, first + AGENT_REFINED_TTL_NS, &c, budget) == POLICY_EXPIRE);
	assert(!policy_refined_claim_budget(&state, first + AGENT_REFINED_TTL_NS + 1, &c, budget));
	assert(!policy_refined_signal_budget(&state, first + AGENT_REFINED_TTL_NS + 2, &c, budget));
}

static void sweep(void)
{
	struct preference_state state = epoch(WAKE_CANDIDATE_MODEL_TCP);
	struct refined_change c = {};
	__u64 now = origin + 20;
	assert(policy_refined_signal_budget(&state, now, &c, budget) == POLICY_ACTIVATE);
	assert(c.remaining_after == budget && c.remaining_before == 0);
	for (unsigned int i = 1; i <= budget; i++) {
		assert(policy_refined_claim_budget(&state, now + i, &c, budget) == POLICY_ADMIT);
		assert(c.ordinal == i && c.remaining_after == budget - i);
	}
	assert(!policy_refined_claim_budget(&state, now + 10, &c, budget));
	assert(policy_refined_signal_budget(&state, now + 11, &c, budget) == POLICY_REFRESH);
	assert(c.remaining_before == 0 && c.remaining_after == budget);
	now += 11 + AGENT_REFINED_TTL_NS;
	assert(policy_refined_claim_budget(&state, now, &c, budget) == POLICY_EXPIRE);
	assert(c.ordinal == 0 && c.remaining_before == budget && !c.remaining_after);
	assert(!policy_refined_status(&state).remaining_after);
	assert(policy_refined_signal_budget(&state, now - 1, &c, budget) == AGENT_REFINED_CONFLICT);
	assert(policy_refined_signal_budget(&state, now, &c, budget) == POLICY_REFRESH && c.revision == 3);
}

static void clock_and_revision_limits(void)
{
	struct preference_state state = epoch(WAKE_CANDIDATE_MODEL_TCP);
	struct refined_change c = {};
	assert(policy_refined_signal_budget(&state, origin, &c, budget) == POLICY_ACTIVATE);
	assert(c.activation_ns == origin && c.revision == 1);
	assert(policy_refined_claim_budget(&state, origin, &c, budget) == POLICY_ADMIT);
	__u64 latest = origin + AGENT_REFINED_MAX_OFFSET;
	assert(policy_refined_signal_budget(&state, latest, &c, budget) == POLICY_REFRESH);
	assert(c.activation_ns == latest && c.revision == 2);
	assert(policy_refined_signal_budget(&state, latest + 1, &c, budget) == AGENT_REFINED_CONFLICT);
	assert(policy_refined_claim_budget(&state, latest + AGENT_REFINED_TTL_NS, &c, budget) == POLICY_EXPIRE);
	assert(c.activation_ns == latest && c.revision == 2);

	/* Seed the documented 24-bit revision field just below saturation. */
	state.refined_word = ((__u64)(AGENT_REFINED_MAX_REVISION - 1) << AGENT_REFINED_BALANCE_BITS) | budget;
	assert(policy_refined_signal_budget(&state, origin + 1, &c, budget) == POLICY_REFRESH);
	assert(c.revision == AGENT_REFINED_MAX_REVISION);
	__u64 final = state.refined_word;
	assert(policy_refined_signal_budget(&state, origin + 2, &c, budget) == AGENT_REFINED_CONFLICT);
	assert(state.refined_word == final);
}

enum { THREADS = 6, SIGNAL_THREADS = 2, SIGNALS_PER_THREAD = 32,
       REVISIONS = 1 + SIGNAL_THREADS * SIGNALS_PER_THREAD,
       CLAIMS_PER_THREAD = 2 * REVISIONS };
static struct preference_state shared;
static pthread_barrier_t ready;
struct result {
	__u64 input;
	struct refined_change change;
};
struct worker {
	unsigned int id, count;
	struct result events[CLAIMS_PER_THREAD];
};

static void *race(void *arg)
{
	struct worker *w = arg;
	int rc = pthread_barrier_wait(&ready);
	assert(!rc || rc == PTHREAD_BARRIER_SERIAL_THREAD);
	int signaling = w->id < SIGNAL_THREADS;
	unsigned int attempts = signaling ? SIGNALS_PER_THREAD : CLAIMS_PER_THREAD;
	for (unsigned int i = 0; i < attempts; i++) {
		struct result *r = &w->events[w->count];
		/* The two senders' disjoint ranges expose timestamp inversions at the CAS. */
		r->input = origin + (signaling ? 1000 + w->id * SIGNALS_PER_THREAD + i : 10000);
		__u32 kind;
		do {
			kind = signaling ? policy_refined_signal_budget(&shared, r->input, &r->change, budget) :
					   policy_refined_claim_budget(&shared, r->input, &r->change, budget);
		} while (kind == AGENT_REFINED_CONFLICT);
		if (signaling) assert(kind == POLICY_REFRESH);
		else assert(kind == POLICY_ADMIT || kind == 0);
		w->count += kind != 0;
		sched_yield();
	}
	return NULL;
}

static void record_debit(const struct refined_change *c, unsigned int k, __u32 *debits)
{
	assert(c->revision >= 1 && c->revision <= REVISIONS && c->ordinal >= 1 && c->ordinal <= k);
	assert(c->remaining_before == k - c->ordinal + 1 && c->remaining_after == k - c->ordinal);
	__u32 bit = 1U << (c->ordinal - 1);
	assert(!(debits[c->revision] & bit));
	debits[c->revision] |= bit;
}

static void concurrent(void)
{
	struct result signals[REVISIONS + 1] = {};
	__u32 debits[REVISIONS + 1] = {};
	struct worker workers[THREADS] = {};
	pthread_t threads[THREADS];
	struct refined_change c = {};
	shared = epoch(WAKE_CANDIDATE_MODEL_TCP);
	signals[1].input = origin + 100;
	assert(policy_refined_signal_budget(&shared, signals[1].input, &signals[1].change, budget) == POLICY_ACTIVATE);
	unsigned int k = signals[1].change.remaining_after;
	assert(k > 0 && k < 32);
	assert(policy_refined_claim_budget(&shared, origin + 101, &c, budget) == POLICY_ADMIT);
	record_debit(&c, k, debits);
	assert(!pthread_barrier_init(&ready, NULL, THREADS));
	for (unsigned int i = 0; i < THREADS; i++) {
		workers[i].id = i;
		assert(!pthread_create(&threads[i], NULL, race, &workers[i]));
	}
	for (unsigned int i = 0; i < THREADS; i++) {
		assert(!pthread_join(threads[i], NULL));
		for (unsigned int j = 0; j < workers[i].count; j++) {
			const struct result *r = &workers[i].events[j];
			if (i < SIGNAL_THREADS) {
				assert(r->change.revision >= 2 && r->change.revision <= REVISIONS);
				assert(signals[r->change.revision].input == 0);
				signals[r->change.revision] = *r;
			} else record_debit(&r->change, k, debits);
		}
	}
	assert(!pthread_barrier_destroy(&ready));
	while (policy_refined_claim_budget(&shared, origin + 10000, &c, budget) == POLICY_ADMIT)
		record_debit(&c, k, debits);
	__u64 latest = 0;
	for (unsigned int rev = 1; rev <= REVISIONS; rev++) {
		const struct result *r = &signals[rev];
		assert(r->input && r->change.revision == rev);
		if (r->input > latest) latest = r->input;
		assert(r->change.activation_ns == latest && r->change.remaining_after == k);
		unsigned int spent = __builtin_popcount(debits[rev]);
		assert(debits[rev] == (1U << spent) - 1);
		if (rev < REVISIONS) assert(signals[rev + 1].change.remaining_before == k - spent);
		else assert(spent == k);
	}
}

int main(int argc, char **argv)
{
	assert(argc == 2 || argc == 3);
	if (argc == 3) {
		assert(!strcmp(argv[2], "1") || !strcmp(argv[2], "8"));
		budget = argv[2][0] - '0';
	}
	if (!strcmp(argv[1], "burst")) burst();
	else if (!strcmp(argv[1], "sweep")) sweep();
	else if (!strcmp(argv[1], "continuation")) continuation();
	else if (!strcmp(argv[1], "limits")) clock_and_revision_limits();
	else if (!strcmp(argv[1], "concurrent")) concurrent();
	else return 2;
	return 0;
}
