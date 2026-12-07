"""Exercise real receipt shape, full high-load gate, recovery, and moderate diagnostic fallback."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from followup09 import campaign


class Followup09CampaignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.revised, cls.heavy = campaign.load_sources()

    def setUp(self):
        self.state = campaign.new_campaign(self.revised, self.heavy, 'ab' * 32)
        self.sessions = set()

    def native(self, intent, ids, setting):
        self.assertNotIn(intent['session_id'], self.sessions)
        self.sessions.add(intent['session_id'])
        self.assertEqual(ids, self.state['design']['compositions'][intent['composition']])
        source = next(r for r in self.revised['trials'] if r['ok'] and r['composition'] == intent['composition']
                      and r['policy'] == intent['policy'] and r['contention'] == 'high')
        result = {k: deepcopy(source[k]) for k in ('ok', 'reliability_v2', 'agents', 'policy_evidence',
                                                   'cleanup', 'observer', 'background', 'pressure')}
        result['followup09'] = True
        if intent['contention'] == 'high':
            for worker in result['background']:
                worker['load_mode'] = 'continuous'
                worker['target_duty_fraction'] = 1.0
        return result

    def checked(self):
        campaign.validate_snapshot(self.state, self.revised, self.heavy, self.state['protocol_sha256'])

    def test_high_pilot_checks_both_frozen_clients_and_precedes_any_five_agent_work(self):
        self.state['fixed_trajectory'] = True
        def dispatch(intent, ids, setting):
            roster = self.state['design']['compositions']['mixed']
            self.assertEqual(ids, roster[:2])
            self.assertEqual((intent['policy'], setting['workers'], len(setting['workload_cpus'])), ('B1', 4, 2))
            data = self.native(intent, roster, setting)
            data['fixed_trajectory'] = True
            data['agents'] = data['agents'][:2]
            data['cleanup'] = dict.fromkeys(ids, True)
            for a in data['agents']:
                n = a['tool_calls']
                a.update(fixed_trajectory=True, matching_tool_calls=n, matching_action_statuses=n,
                         matching_exit_codes=n-1, matching_shell_actions=n-1, matching_patch_actions=1,
                         fixed_record_tool_cpu_ns=9, fixed_replay_tool_cpu_ns=17)
            return data
        self.assertTrue(campaign.run_pilot(self.state, lambda _: None, dispatch))
        self.assertTrue(campaign.run_pilot(self.state, lambda _: None, self.fail))
        self.checked()
        pilot, = self.state['pilot_attempts']
        pilot['agents'][1]['matching_exit_codes'] -= 1
        with self.assertRaisesRegex(ValueError, 'pilot receipt'):
            self.checked()
        self.state.pop('pilot_attempts')
        self.state['active'] = campaign.assignment(self.state, campaign.gate_order()[0], 1)
        with self.assertRaisesRegex(ValueError, 'without the high-contention pilot'):
            self.checked()

    def test_all_five_gates_required_before_27_comparisons_and_18_diagnostics(self):
        campaign.execute(self.state, lambda _: None, self.native, qualify_only=True)
        self.checked()
        self.assertTrue(self.state['gate_ok'])
        self.assertEqual(len(self.state['validation']), 5)
        self.assertEqual(self.state['trials'], [])
        campaign.execute(self.state, lambda _: None, self.native)
        self.checked()
        self.assertEqual(list(map(len, (self.state['trials'], self.state['diagnostics']))), [27, 18])
        self.assertEqual(self.state['state'], 'completed')
        bad = deepcopy(self.state)
        bad['validation'][0]['agents'][0]['recording_sha256'] = 'ff' * 32
        with self.assertRaises(ValueError):
            campaign.validate_snapshot(bad, self.revised, self.heavy, bad['protocol_sha256'])
        self.assertFalse(campaign.can_revise(self.state))

    def test_no_pooling_across_failed_runs_and_only_moderate_fallback(self):
        def fail_one(intent, ids, setting):
            row = self.native(intent, ids, setting)
            if intent['stage'] == 'validation' and intent['policy'] == 'B3':
                row['ok'] = False
                row['agents'][intent['attempt'] - 1]['ok'] = False
            return row
        campaign.execute(self.state, lambda _: None, fail_one)
        self.checked()
        self.assertEqual(self.state['state'], 'completed_diagnostics_only')
        self.assertEqual(len(self.state['validation']), 6)
        self.assertEqual(self.state['trials'], [])
        self.assertEqual({r['contention'] for r in self.state['diagnostics']}, {'moderate'})
        self.assertEqual(len(self.state['diagnostics']), 9)
        self.assertTrue(campaign.can_revise(self.state))

    def test_interruption_uses_fresh_session_and_does_not_retry_measured_divergence(self):
        def interrupted(intent, ids, setting):
            self.sessions.add(intent['session_id'])
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            campaign.execute(self.state, lambda _: None, interrupted)
        self.checked()
        def fail_one(intent, ids, setting):
            row = self.native(intent, ids, setting)
            if intent['stage'] == 'trials' and intent['order'] == 1:
                row['ok'] = row['agents'][0]['ok'] = False
            return row
        campaign.execute(self.state, lambda _: None, fail_one)
        self.checked()
        self.assertEqual(len(self.state['prior_attempts']), 1)
        self.assertEqual(self.state['state'], 'completed_with_failures')
        self.assertEqual([r['order'] for r in self.state['trials'] if not r['ok']], [1])
        self.assertEqual(len(self.sessions), 51)

    def test_gate_checks_frozen_work_overlap_and_raw_scheduler_mode(self):
        desc = campaign.gate_order()[-1]
        expected = campaign.assignment(self.state, desc, 1)
        native = self.native(expected, expected['assigned_ids'], self.state['freeze']['high'])
        row = {**native, **expected}
        for field in ('overlap', 'patch', 'transport', 'mode', 'affinity', 'background'):
            other = deepcopy(row)
            if field == 'overlap':
                other['agents'][0]['finished_ns'] = other['agents'][0]['started_ns'] + 1
            elif field == 'patch':
                other['agents'][0]['patch_sha256'] = '00' * 32
            elif field == 'transport':
                other['agents'][1]['relay']['outbound_post_attempts'] = 1
            elif field == 'mode':
                other['policy_evidence']['attached']['real_policy'] = 'off'
            elif field == 'affinity':
                other['agents'][1]['affinity'] = [1, 2]
            else:
                other['background'][0]['iterations'] = 0
            with self.subTest(field=field):
                self.assertFalse(campaign.full_validation(self.state, other))

    def test_setup_exception_retires_intent_and_preserves_private_message(self):
        def setup_failure(*_):
            raise RuntimeError('private native detail')
        with self.assertRaises(RuntimeError):
            campaign.execute(self.state, lambda _: None, setup_failure)
        self.checked()
        self.assertIsNone(self.state['active'])
        row, = self.state['prior_attempts']
        self.assertEqual((row['reason'], row['error_type']), ('dispatch_failed', 'RuntimeError'))
        self.assertNotIn('private native detail', repr(row))
        self.assertTrue(campaign.can_revise(self.state))

if __name__ == '__main__':
    unittest.main()
