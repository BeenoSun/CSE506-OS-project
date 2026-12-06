import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from replay_local_checks import bind_tape_tools, compare_local, local_agent
from replay_tape import make_exchange, request_signature, write_tape
from restricted_hook import digest
from restricted_workloads import prepare
from verify_real_demo import EvidenceError


class LocalReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / 'run.json').write_text('{}')
        project = self.root / 'project'
        fixture = prepare('intervals', project)
        fixture['prompt_sha256'] = hashlib.sha256(fixture.pop('prompt').encode()).hexdigest()
        fixture['observed_initial_sha256'] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                              for p in project.iterdir()}
        self.directory = self.root / 'agents' / '1'
        impl = self.directory / 'implementation' / 'intervals.py'
        impl.parent.mkdir(parents=True)
        impl.write_bytes(b'# changed\n')
        acceptance = {'uid': 1000, 'euid': 1000, 'ok': True, 'name': 'intervals',
                      'implementation_sha256': {'intervals.py': hashlib.sha256(impl.read_bytes()).hexdigest()},
                      'changed_implementation': ['intervals.py'],
                      'checks': [{'kind': 'acceptance', 'ok': True, 'returncode': 0, 'timed_out': False}]}
        self.save('fixture.json', fixture)
        self.save('acceptance.json', acceptance)
        self.save('workspace.json', {'final_source_sha256': acceptance['implementation_sha256']})
        self.tasks = [{'type': 'task_start', 'ts_ns': 110, 'task_id': 1, 'uid': 1000, 'euid': 1000,
                       'cpu': 0, 'pid': 1200},
                      {'type': 'codex_event', 'task_id': 1, 'event_type': 'item.completed',
                       'item_type': 'command_execution', 'item_status': 'failed', 'item_exit_code': 1},
                      {'type': 'task_result', 'pid': 1200, 'task_id': 1, 'completed': True,
                       'returncode': 0, 'timed_out': False, 'request_budget_exhausted': False,
                       'started_ns': 100, 'finished_ns': 220, 'prompt_sha256': fixture['prompt_sha256']}]
        self.save('tasks.jsonl', self.tasks)
        shell = {'tool_name': 'Bash', 'tool_use_id': 'b' * 64, 'command_sha256': 'c' * 64}
        self.hooks = [
            {'event': 'PreModelRequest', 'request_key': 'a' * 64},
            {'event': 'PostModelRequest', 'request_key': 'a' * 64, 'status': 'completed', 'error_present': False},
            {'event': 'PreToolUse', **shell}, {'event': 'PostToolUse', 'tool_response_present': True, **shell},
            {'event': 'Stop'}]
        for i, hook in enumerate(self.hooks):
            hook.update(uid=1000, euid=1000, nearest_codex_ancestor={'pid': 1200}, entry_ns=120 + i * 10,
                        synthetic=False, guard={'decision': 'allow' if hook['event'] == 'PreToolUse' else 'observe',
                                                'violations': []})
        self.save('hooks.jsonl', self.hooks)

    def save(self, name, data):
        text = '\n'.join(map(json.dumps, data)) if name.endswith('jsonl') else json.dumps(data)
        (self.directory / name).write_text(text + '\n')

    def test_identical_decisions_with_different_wall_times(self):
        live = local_agent(self.root, 1)
        self.hooks[3]['entry_ns'] += 4
        self.save('hooks.jsonl', self.hooks)
        replay = local_agent(self.root, 1)
        self.assertEqual(compare_local(live, replay)['tool_wall_differences_ns'], [4])
        self.assertEqual(replay['cli_tool_outcomes'][0]['exit_code'], 1)
        self.assertEqual(replay['outside_model_wall_ns'], 110)

    def test_same_command_but_different_exit_is_divergent(self):
        live = local_agent(self.root, 1)
        self.tasks[1].update(item_exit_code=0, item_status='completed')
        self.save('tasks.jsonl', self.tasks)
        with self.assertRaisesRegex(EvidenceError, 'cli_tool_outcomes'):
            compare_local(live, local_agent(self.root, 1))

    def test_missing_command_exit_is_rejected(self):
        del self.tasks[1]['item_exit_code']
        self.save('tasks.jsonl', self.tasks)
        with self.assertRaisesRegex(EvidenceError, 'exit code'):
            local_agent(self.root, 1)

    def test_unrelated_workspace_file_is_rejected(self):
        path = self.directory / 'fixture.json'
        fixture = json.loads(path.read_text())
        fixture['observed_initial_sha256']['unrelated'] = 'f' * 64
        self.save('fixture.json', fixture)
        with self.assertRaisesRegex(EvidenceError, 'initial workspace'):
            local_agent(self.root, 1)

    def test_archived_implementation_is_bound_to_acceptance(self):
        (self.directory / 'implementation' / 'intervals.py').write_text('changed after acceptance')
        with self.assertRaisesRegex(EvidenceError, 'retained implementation'):
            local_agent(self.root, 1)

    def test_reordered_or_changed_call_is_rejected(self):
        live = local_agent(self.root, 1)
        changed = copy.deepcopy(live)
        changed['tool_calls'][0]['call_id_sha256'] = 'a' * 64
        with self.assertRaisesRegex(EvidenceError, 'tool_calls'):
            compare_local(live, changed)
        self.hooks[3]['tool_use_id'] = 'd' * 64
        self.save('hooks.jsonl', self.hooks)
        with self.assertRaisesRegex(EvidenceError, 'unmatched'):
            local_agent(self.root, 1)

    def make_tape(self, event_item=None, final_items=()):
        path = self.root / 'tape.json'
        events = [{'type': 'response.created', 'response': {}}]
        if event_item is not None:
            events.append({'type': 'response.output_item.done', 'item': event_item})
        events.append({'type': 'response.completed', 'response': {'output': list(final_items)}})
        payload = ''.join('data: ' + json.dumps(e) + '\n\n' for e in events).encode()
        first = make_exchange(request_signature({'input': 'test'}), [(100, payload[:12]), (200, payload[12:])])
        other = make_exchange(request_signature({'input': 'result'}), [(100, b'data: {"type":"response.created"}\n\n'
            b'data: {"type":"response.completed","response":{"output":[]}}\n\n')])
        write_tape(path, 'intervals', [first, other])
        return path

    @staticmethod
    def bound_summary():
        return {'workload': 'intervals', 'model_requests': 2, 'hook_sequence': ['PreModelRequest',
                'PostModelRequest', 'PreToolUse', 'PostToolUse', 'PreModelRequest', 'PostModelRequest', 'Stop'],
                'tool_calls': [{'name': 'Bash', 'call_id_sha256': digest('call_x'),
                                'command_sha256': hashlib.sha256(b'ls').hexdigest()}]}

    def test_tape_tool_identity_arguments_and_request_position(self):
        item = {'type': 'function_call', 'name': 'exec_command', 'arguments': '{"cmd":"ls"}', 'call_id': 'call_x'}
        tape = self.make_tape(item, [item])
        local = self.bound_summary()
        bound = bind_tape_tools(tape, local)[0]
        self.assertEqual((bound['exchange'], bound['next_request'], bound['shell_command_digest_checked']),
                         (1, 2, True))
        overlapped = copy.deepcopy(local)
        seq = overlapped['hook_sequence']
        seq[3:5] = ['PreModelRequest', 'PostToolUse']
        with self.assertRaisesRegex(EvidenceError, 'local hook'):
            bind_tape_tools(tape, overlapped)
        local['tool_calls'][0]['command_sha256'] = '0' * 64
        with self.assertRaisesRegex(EvidenceError, 'local hook'):
            bind_tape_tools(tape, local)

    def test_tape_terminal_summary_fallback_and_disagreeing_stream(self):
        item = {'type': 'function_call', 'name': 'exec_command', 'arguments': '{"cmd":"ls"}', 'call_id': 'call_x'}
        tape = self.make_tape(None, [item])
        self.assertEqual(len(bind_tape_tools(tape, self.bound_summary())), 1)
        tape.unlink()
        tape = self.make_tape(item, [{**item, 'call_id': 'different'}])
        with self.assertRaisesRegex(EvidenceError, 'streamed tool'):
            bind_tape_tools(tape, self.bound_summary())

    def test_different_final_regression_test_is_divergence(self):
        live = local_agent(self.root, 1)
        self.save('workspace.json', {'final_source_sha256': {**live['final_workspace_sha256'],
                                                          'test_added.py': 'e' * 64}})
        with self.assertRaisesRegex(EvidenceError, 'final_workspace'):
            compare_local(live, local_agent(self.root, 1))

    def test_verified_public_profile_rejects_changed_contract_test(self):
        from restricted_workloads import REPLAY_CONTRACT_PROFILE, fixture_files
        fixture = json.loads((self.directory / 'fixture.json').read_text())
        fixture['profile'] = REPLAY_CONTRACT_PROFILE
        (self.root / 'run.json').write_text(json.dumps({'fixture_profiles': {'intervals': REPLAY_CONTRACT_PROFILE}}))
        fixture['source_sha256'] = {p: hashlib.sha256(text.encode()).hexdigest() for p, text in
                                    fixture_files('intervals', REPLAY_CONTRACT_PROFILE).items()}
        fixture['observed_initial_sha256'] = dict(fixture['source_sha256'])
        self.save('fixture.json', fixture)
        final = json.loads((self.directory / 'workspace.json').read_text())
        final['final_source_sha256']['test_replay_contract.py'] = fixture['source_sha256']['test_replay_contract.py']
        final['final_source_sha256']['test_regression.py'] = 'd' * 64
        self.save('workspace.json', final)
        local = local_agent(self.root, 1)
        self.assertEqual(local['fixture_profile'], REPLAY_CONTRACT_PROFILE)
        self.assertEqual(local['regression_test_changes'], ['test_regression.py'])
        final['final_source_sha256']['test_replay_contract.py'] = 'f' * 64
        self.save('workspace.json', final)
        with self.assertRaisesRegex(EvidenceError, 'contract test changed'):
            local_agent(self.root, 1)

    def test_declared_profile_requires_matching_fixture(self):
        (self.root / 'run.json').write_text('{"fixture_profiles":{"intervals":"replay-public-contract-v1"}}')
        with self.assertRaisesRegex(EvidenceError, 'declared run profile'):
            local_agent(self.root, 1)

    def test_ledger_versions_validate_only_their_original_contract_bytes(self):
        from restricted_workloads import REPLAY_CONTRACT_PROFILE, REPLAY_LEDGER_PROFILE, fixture_files
        fixture = json.loads((self.directory / 'fixture.json').read_text())
        acceptance = json.loads((self.directory / 'acceptance.json').read_text())
        before = self.directory / 'implementation' / 'intervals.py'
        implementation = before.with_name('ledger.py')
        before.rename(implementation)
        code_digest = hashlib.sha256(implementation.read_bytes()).hexdigest()
        acceptance.update(name='ledger', implementation_sha256={'ledger.py': code_digest},
                          changed_implementation=['ledger.py'])
        self.save('acceptance.json', acceptance)
        initial_contracts = []
        for profile in (REPLAY_CONTRACT_PROFILE, REPLAY_LEDGER_PROFILE):
            catalog = fixture_files('ledger', profile)
            initial = {p: hashlib.sha256(v.encode()).hexdigest() for p, v in catalog.items()}
            fixture.update(name='ledger', profile=profile, implementation_files=['ledger.py'],
                           source_sha256=initial, observed_initial_sha256=initial,
                           public_test_command='python3 -m unittest -v')
            (self.root / 'run.json').write_text(json.dumps({'fixture_profiles': {'ledger': profile}}))
            self.save('fixture.json', fixture)
            self.save('workspace.json', {'final_source_sha256': {**initial, 'ledger.py': code_digest}})
            self.assertEqual(local_agent(self.root, 1)['fixture_profile'], profile)
            initial_contracts.append(initial['test_replay_contract.py'])
        self.assertNotEqual(*initial_contracts)
        fixture['observed_initial_sha256']['test_replay_contract.py'] = initial_contracts[0]
        self.save('fixture.json', fixture)
        with self.assertRaisesRegex(EvidenceError, 'initial workspace'):
            local_agent(self.root, 1)
