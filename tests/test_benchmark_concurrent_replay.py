import json
import os
from pathlib import Path
import select
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_concurrent_replay as concurrent


def frozen():
    return {"status": "frozen", "tool_intensive": ["first"], "transition_intensive": ["second"],
            "candidates": [{"instance_id": name, "screening": "accepted", "replay": "passed"}
                           for name in ("first", "second")]}


class ConcurrentReplayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "observation"
        self.attached = threading.Event()
        self.receipts = {}
        self.identities = {}
        self.validate = Mock(side_effect=lambda instance, result: {"instance_id": instance})

    def measure(self, instance, slot, on_supervisor, read):
        # The real child inherits its own descriptor via pass_fds.
        with os.fdopen(os.dup(read), "rb", buffering=0) as gate:
            self.identities[slot] = os.fstat(gate.fileno()).st_ino
            on_supervisor(200 + slot)
            self.assertTrue(select.select([gate], [], [], 4)[0], "gate remained blocked")
            token = gate.read(1)
            self.receipts[instance] = (token, self.attached.is_set())
        return {"instance": instance}

    @contextmanager
    def observer(self, directory, pids, duration):
        self.assertEqual((directory, pids, duration), (self.directory, [200, 201], 10))
        self.assertEqual(self.receipts, {})
        self.attached.set()
        yield
        self.assertEqual(len(self.receipts), 2)
        (directory / "status.json").write_text(json.dumps({"lost_events": 0, "ok": True}))
        (directory / "wakes.jsonl").write_text('{"event": 1}\n')

    def test_two_distinct_gates_release_after_observer_and_validate_after_drain(self):
        def summarize(records, wakes, status):
            self.assertEqual(records, [{"instance_id": "first"}, {"instance_id": "second"}])
            self.assertEqual(list(wakes), [{"event": 1}])
            self.assertEqual(status, {"ok": True, "lost_events": 0})
            return {"ok": True}
        with patch.object(concurrent, "observe", self.observer), \
                patch.object(concurrent, "_scheduler_sequence", return_value=12), \
                patch.object(concurrent, "summarize_concurrent", summarize):
            result = concurrent.run_concurrent(frozen(), self.directory, self.measure, self.validate, 10)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(self.receipts, {"first": (b"1", True), "second": (b"1", True)})
        self.assertEqual(len(set(self.identities.values())), 2)
        self.assertEqual(self.validate.call_count, 2)

    def test_observer_failure_unblocks_both_workers_without_starting(self):
        with patch.object(concurrent, "observe", side_effect=RuntimeError("attach failed")), \
                patch.object(concurrent, "_scheduler_sequence", return_value=12):
            with self.assertRaisesRegex(RuntimeError, "attach failed"):
                concurrent.run_concurrent(frozen(), self.directory, self.measure, self.validate, 10)
        self.assertEqual(self.receipts, {"first": (b"", False), "second": (b"", False)})
        self.validate.assert_not_called()

    def test_scheduler_enable_sequence_change_invalidates_run(self):
        with patch.object(concurrent, "observe", self.observer), \
                patch.object(concurrent, "_scheduler_sequence", side_effect=[12, 13]):
            with self.assertRaisesRegex(RuntimeError, "scheduler changed"):
                concurrent.run_concurrent(frozen(), self.directory, self.measure, self.validate, 10)
        self.validate.assert_not_called()

    def test_selected_pair_requires_frozen_distinct_accepted_replays(self):
        self.assertEqual(concurrent.selected_pair(frozen()), ["first", "second"])
        for edit in (lambda r: r.update(status="provisional"),
                     lambda r: r.update(transition_intensive=["first"]),
                     lambda r: r["candidates"][1].update(screening="rejected"),
                     lambda r: r["candidates"][1].update(replay="pending")):
            ranking = frozen()
            edit(ranking)
            with self.subTest(ranking=ranking), self.assertRaises(ValueError):
                concurrent.selected_pair(ranking)


if __name__ == "__main__":
    unittest.main()
