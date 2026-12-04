"""Check wake context joins across PID reuse, exec and concurrent agents."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from wake_roles import WakeRoleIndex, tool_result_landmarks


def agent(pid, start_ticks, helper, window):
    tasks = [{'type': 'task_start', 'pid': pid, 'start_ticks': start_ticks}]
    hooks = [{'pid': helper, 'event': 'PreToolUse', 'ancestors': [{'start_ticks': 321}],
              'bridges': [{'window_id': window, 'action': 'BEGIN'}]}]
    return {'tasks': tasks, 'hooks': hooks}


class WakeRolesTests(unittest.TestCase):
    def test_tool_result_requires_one_ordered_item_pair_inside_hook_interval(self):
        hooks = [{'event': 'PreToolUse', 'tool_key': 'abc', 'tool_name': 'Bash',
                  'guard': {'decision': 'allow'}, 'entry_ns': 10, 'bridges': [
                      {'window_id': 6, 'action': 'BEGIN', 'phase': 'tool'}]},
                 {'event': 'PostToolUse', 'tool_key': 'abc', 'entry_ns': 70, 'bridges': []}]
        items = [{'type': 'codex_event', 'item_type': 'command_execution',
                  'event_type': kind, 'received_ns': ns}
                 for kind, ns in [('item.started', 30), ('item.completed', 60)]]
        self.assertEqual(tool_result_landmarks(items, hooks)[6]['item_completed_received_ns'], 60)
        self.assertEqual(tool_result_landmarks(items + [items[-1]], hooks), {})
        items[-1]['received_ns'] = 71
        self.assertEqual(tool_result_landmarks(items, hooks), {})

    def test_same_pid_in_another_lifetime_does_not_match_helper(self):
        index = WakeRoleIndex([agent(101, 100, 202, 7)])
        wake = {'pid': 101, 'waker_pid': 202, 'waker_start_ticks': 321,
                'waker_target_depth': 1, 'window_id': 7}
        self.assertEqual(index.classify(wake)['role'], 'opening_hook_helper')
        wake['waker_start_ticks'] = 400
        self.assertEqual(index.classify(wake)['role'], 'direct_descendant')
        self.assertNotIn('hook_event', index.classify(wake))

    def test_foreign_hook_context_keeps_its_owner_separate(self):
        index = WakeRoleIndex([agent(101, 100, 202, 7), agent(102, 200, 203, 8)])
        wake = {'pid': 102, 'waker_pid': 202, 'waker_start_ticks': 321,
                'waker_target_depth': -1, 'window_id': 8}
        self.assertEqual(index.classify(wake)['role'], 'other_agent_hook_helper')

    def test_exec_names_remain_sampling_history_without_tool_identity(self):
        owner = agent(101, 100, 202, 7)
        for exe in ('bash', 'python'):
            owner['tasks'].append({'type': 'process_tree_snapshot', 'processes':
                                   [{'pid': 304, 'start_ticks': 320, 'exe': exe}]})
        wake = {'pid': 101, 'waker_pid': 304, 'waker_start_ticks': 320,
                'waker_target_depth': 2, 'window_id': 7}
        result = WakeRoleIndex([owner]).classify(wake)
        self.assertEqual(result['sampled_programs'], ['bash', 'python'])
        self.assertEqual(result['role'], 'nested_descendant')
