"""Join a kernel wake context to identities in a verified restricted trial.

The kernel supplies the waker's group-leader PID and start ticks. Hook records
identify helpers by that same lifetime. Sampled executable names describe the
process at its sampling times, which can differ from the wake after an exec.
The kernel stack determines whether the context was exiting or interrupted.
"""
from collections import defaultdict

ITEM_TYPE = {'Bash': 'command_execution', 'apply_patch': 'file_change'}


def tool_result_landmarks(tasks, hooks):
    """Find one matching CLI item pair within an accepted, serial tool call.

    The CLI does not expose the hook tool ID in retained item metadata. A
    one-to-one type/time match corroborates the boundary. Missing, ambiguous or
    delayed item pairs yield no landmark. Receipt includes event delivery time.
    """
    items = [row for row in tasks if row['type'] == 'codex_event']
    landmarks = {}
    pre = None
    windows = []
    for hook in hooks:
        if hook['event'] == 'PreToolUse' and hook.get('guard', {}).get('decision') == 'allow':
            pre, windows = hook, []
        if pre is None:
            continue
        windows.extend(b['window_id'] for b in hook['bridges']
                       if b['action'] == 'BEGIN' and b.get('phase') == 'tool')
        if hook['event'] != 'PostToolUse':
            continue
        item_type = ITEM_TYPE.get(pre['tool_name'])
        matched = [item for item in items if item_type and item.get('item_type') == item_type
                   and pre['entry_ns'] <= item['received_ns'] <= hook['entry_ns']]
        if pre['tool_key'] == hook['tool_key'] and [item['event_type'] for item in matched] == [
                'item.started', 'item.completed']:
            landmark = {'item_type': item_type, 'tool_name': pre['tool_name'],
                        'item_started_received_ns': matched[0]['received_ns'],
                        'item_completed_received_ns': matched[1]['received_ns'],
                        'post_tool_entry_ns': hook['entry_ns']}
            for window in windows:
                landmarks[window] = landmark
        pre = None
    return landmarks


class WakeRoleIndex:
    def __init__(self, agents):
        self.targets = set()
        self.hooks = {}
        self.boundaries = {}
        self.programs = defaultdict(set)
        self.tool_items = {}
        for agent in agents:
            start = next(row for row in agent['tasks'] if row['type'] == 'task_start')
            target = start['pid']
            self.targets.add((target, start['start_ticks']))
            for window, landmark in tool_result_landmarks(agent['tasks'], agent['hooks']).items():
                self.tool_items[target, window] = landmark
            for record in agent['hooks']:
                helper = record['ancestors'][0]
                identity = (record['pid'], helper['start_ticks'])
                self.hooks[identity] = (target, record['event'])
                for bridge in record['bridges']:
                    self.boundaries[target, bridge['window_id'], bridge['action']] = identity
            for record in agent['tasks']:
                if record['type'] == 'process_tree_snapshot':
                    for process in record['processes']:
                        self.programs[process['pid'], process['start_ticks']].add(process['exe'])

    def tool_item(self, window_id, target_pid):
        return self.tool_items.get((target_pid, window_id))

    def classify(self, enqueue):
        """Report identity independently of the mechanism seen on the kernel stack."""
        target = enqueue['pid']
        identity = (enqueue['waker_pid'], enqueue.get('waker_start_ticks'))
        window = (target, enqueue['window_id'])
        depth = enqueue.get('waker_target_depth', -1)
        hook_owner, event = self.hooks.get(identity, (None, None))
        if self.boundaries.get((*window, 'BEGIN')) == identity:
            role = 'opening_hook_helper'
        elif self.boundaries.get((*window, 'END')) == identity:
            role = 'closing_hook_helper'
        elif hook_owner is not None:
            role = 'agent_hook_helper' if hook_owner == target else 'other_agent_hook_helper'
        elif identity in self.targets:
            role = 'coordinator' if identity[0] == target else 'other_coordinator'
        elif depth == 1:
            role = 'direct_descendant'
        elif 2 <= depth <= 4:
            role = 'nested_descendant'
        else:
            role = 'unattributed_context'
        result = {'role': role, 'waker_start_ticks': identity[1], 'target_depth': depth,
                  'sampled_programs': sorted(self.programs.get(identity, ()))}
        if event is not None:
            result['hook_event'] = event
        return result
