/* Run the scheduler's inline decisions against deterministic, unprivileged inputs. */
#define AGENT_POLICY_TEST
#include <assert.h>
#include <pthread.h>
#include <string.h>
#include "../src/agent_shared.h"

static const __u64 opened = 1000000000ULL;

static struct preference_state model_window(void)
{
	return (struct preference_state){
		.start_ticks = 700, .window_id = 13, .candidate = WAKE_CANDIDATE_MODEL_TCP,
	};
}

static int signal_model(struct preference_state *state, __u64 now)
{
	return policy_activate_process(state, 13, 700, WAKE_CANDIDATE_MODEL_TCP, now);
}

static void shared_budget(void)
{
	struct preference_state state = model_window();
	__u32 ordinal = 0;
	assert(!policy_claim_process(&state, opened, &ordinal));
	assert(signal_model(&state, opened));
	assert(!policy_claim_process(&state, opened - 1, &ordinal));
	for (__u32 i = 1; i <= AGENT_POLICY_MAX_ADMISSIONS; i++) {
		assert(!signal_model(&state, opened + i));
		assert(policy_claim_process(&state, opened + i, &ordinal) == POLICY_ADMIT);
		assert(ordinal == i);
	}
	assert(!signal_model(&state, opened + 100));
	assert(!policy_claim_process(&state, opened + 101, &ordinal));
	assert(state.activation_ns == opened);
}

static void expiry(void)
{
	struct preference_state state = model_window();
	__u32 ordinal = 0;
	__u64 expires = opened + AGENT_POLICY_TTL_NS;
	assert(signal_model(&state, opened));
	assert(policy_claim_process(&state, expires - 1, &ordinal) == POLICY_ADMIT);
	assert(!signal_model(&state, expires - 1));
	assert(policy_claim_process(&state, expires, &ordinal) == POLICY_EXPIRE);
	assert(!signal_model(&state, expires + 1));
	assert(!policy_claim_process(&state, expires + 1, &ordinal));
}

static void identity_and_generation(void)
{
	struct preference_state state = model_window();
	assert(!policy_activate_process(&state, 13, 701, WAKE_CANDIDATE_MODEL_TCP, opened));
	assert(!policy_activate_process(&state, 12, 700, WAKE_CANDIDATE_MODEL_TCP, opened));
	assert(!policy_activate_process(&state, 13, 700, WAKE_CANDIDATE_HOOK_CONTINUATION, opened));
	assert(signal_model(&state, opened));

	/* The controller replaces the authorization at a new boundary. */
	state = (struct preference_state){
		.start_ticks = 700, .window_id = 14, .candidate = WAKE_CANDIDATE_HOOK_CONTINUATION,
	};
	assert(!signal_model(&state, opened + 1));
	assert(policy_activate_process(&state, 14, 700, WAKE_CANDIDATE_HOOK_CONTINUATION, opened + 2));
}

static void single(void)
{
	struct preference_state state = model_window();
	__u32 tcp = WAKE_CANDIDATE_MODEL_TCP;
	assert(policy_single_matches(&state, 13, 700, tcp, opened, opened + 1));
	assert(!policy_single_matches(&state, 12, 700, tcp, opened, opened + 1));
	assert(!policy_single_matches(&state, 13, 701, tcp, opened, opened + 1));
	assert(!policy_single_matches(&state, 13, 700, WAKE_CANDIDATE_HOOK_CONTINUATION, opened, opened + 1));
	assert(!policy_single_matches(&state, 13, 700, WAKE_CANDIDATE_NONE, opened, opened + 1));
	assert(!policy_single_matches(&state, 13, 700, tcp, opened, opened - 1));
	assert(!policy_single_matches(&state, 13, 700, tcp, opened, opened + AGENT_POLICY_TTL_NS));
}

static struct preference_state shared;
static pthread_barrier_t start;
static unsigned int activations, claims[AGENT_POLICY_MAX_ADMISSIONS + 1];

static void *claim_concurrently(void *unused)
{
	(void)unused;
	int rc = pthread_barrier_wait(&start);
	assert(!rc || rc == PTHREAD_BARRIER_SERIAL_THREAD);
	if (signal_model(&shared, opened))
		__sync_fetch_and_add(&activations, 1);
	for (unsigned int i = 0; i < 2 * AGENT_POLICY_MAX_ADMISSIONS; i++) {
		__u32 ordinal = 0;
		if (policy_claim_process(&shared, opened + 1, &ordinal) == POLICY_ADMIT) {
			assert(ordinal && ordinal <= AGENT_POLICY_MAX_ADMISSIONS);
			__sync_fetch_and_add(&claims[ordinal], 1);
		}
	}
	return NULL;
}

static void concurrent(void)
{
	pthread_t threads[8];
	shared = model_window();
	assert(!pthread_barrier_init(&start, NULL, 8));
	for (size_t i = 0; i < 8; i++)
		assert(!pthread_create(&threads[i], NULL, claim_concurrently, NULL));
	for (size_t i = 0; i < 8; i++)
		assert(!pthread_join(threads[i], NULL));
	assert(activations == 1);
	for (size_t i = 1; i <= AGENT_POLICY_MAX_ADMISSIONS; i++)
		assert(claims[i] == 1);
	assert(!pthread_barrier_destroy(&start));
}

int main(int argc, char **argv)
{
	assert(argc == 2);
	if (!strcmp(argv[1], "budget")) shared_budget();
	else if (!strcmp(argv[1], "expiry")) expiry();
	else if (!strcmp(argv[1], "generation")) identity_and_generation();
	else if (!strcmp(argv[1], "single")) single();
	else if (!strcmp(argv[1], "concurrent")) concurrent();
	else return 2;
	return 0;
}
