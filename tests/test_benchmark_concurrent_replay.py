import json
import os
from copy import deepcopy
from hashlib import sha256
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


def frozen(tools=("first",), transitions=("second",)):
    return {"status": "frozen", "tool_intensive": list(tools), "transition_intensive": list(transitions),
            "candidates": [{"instance_id": name, "screening": "accepted", "replay": "passed"}
                           for name in (*tools, *transitions)]}


def pool_receipts(ranking=None):
    ranking = ranking or frozen()
    rows = [dict(row) for row in ranking["candidates"]]
    identities = {}
    for row in rows:
        instance = row["instance_id"]
        digest = sha256(instance.encode()).hexdigest()
        for stage in ("record_verification", "replay_verification"):
            row[stage] = {"ok": True, "instance_id": instance, "recording_sha256": digest}
        identities[instance] = {"instance_id": instance, "recording_sha256": digest}
    proof = {"ok": True, "agents": [dict(identities[i]) for i in concurrent.selected_pair(ranking)],
             "selected_recordings": {category: [dict(identities[i]) for i in ranking[category]]
                                     for category in ("tool_intensive", "transition_intensive")}}
    return proof, rows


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

    def test_two_or_three_tool_winners_still_supply_a_pair(self):
        ranking = frozen()
        ranking.update(tool_intensive=["second", "first"], transition_intensive=[])
        self.assertEqual(concurrent.selected_pair(ranking), ["second", "first"])
        ranking["tool_intensive"].append("third")
        ranking["candidates"].append({"instance_id": "third", "screening": "accepted", "replay": "passed"})
        self.assertEqual(concurrent.selected_pair(ranking), ["second", "first"])

    def test_proof_binding_allows_either_outcome_and_ignores_agent_order(self):
        proof, rows = pool_receipts()
        proof["agents"].reverse()
        self.assertTrue(concurrent.matches_frozen_pool(proof, frozen(), rows))
        proof.update(ok=False, reason="missing_readiness_signal")
        self.assertTrue(concurrent.matches_frozen_pool(proof, frozen(), rows))

    def test_proof_binding_rejects_changed_pair_and_old_unbound_proofs(self):
        proof, rows = pool_receipts()
        changed = frozen()
        changed["transition_intensive"] = ["third"]
        new = {"instance_id": "third", "screening": "accepted", "replay": "passed"}
        changed["candidates"].append(new)
        rows.append(dict(new, record_verification={"instance_id": "third", "ok": True, "recording_sha256": "c" * 64},
                         replay_verification={"instance_id": "third", "ok": True, "recording_sha256": "c" * 64}))
        self.assertFalse(concurrent.matches_frozen_pool(proof, changed, rows))
        del proof["agents"][0]["recording_sha256"]
        self.assertFalse(concurrent.matches_frozen_pool(proof, frozen(), rows))

    def test_proof_binding_checks_each_current_verification(self):
        for stages in (("record_verification",), ("replay_verification",),
                       ("record_verification", "replay_verification")):
            proof, rows = pool_receipts()
            for stage in stages:
                rows[0][stage]["recording_sha256"] = "f" * 64
            with self.subTest(stages=stages):
                self.assertFalse(concurrent.matches_frozen_pool(proof, frozen(), rows))

    def test_full_pool_binding_rejects_replacement_reordering_and_reclassification(self):
        ranking = frozen(("first", "third", "fourth"), ("second", "fifth"))
        ranking["candidates"].append({"instance_id": "sixth", "screening": "accepted", "replay": "passed"})
        proof, rows = pool_receipts(ranking)
        self.assertTrue(concurrent.matches_frozen_pool(proof, ranking, rows))
        for tools, transitions in (
                (["first", "third", "sixth"], ["second", "fifth"]),
                (["first", "fourth", "third"], ["second", "fifth"]),
                (["first", "third"], ["second", "fourth", "fifth"])):
            changed = dict(ranking, tool_intensive=tools, transition_intensive=transitions)
            with self.subTest(tools=tools, transitions=transitions):
                self.assertEqual(concurrent.selected_pair(changed), concurrent.selected_pair(ranking))
                self.assertFalse(concurrent.matches_frozen_pool(proof, changed, rows))

    def test_full_pool_binding_checks_an_unobserved_winner_against_both_grades(self):
        ranking = frozen(("first", "third"), ("second",))
        for stages in (("record_verification",), ("replay_verification",),
                       ("record_verification", "replay_verification")):
            proof, rows = pool_receipts(ranking)
            winner = next(row for row in rows if row["instance_id"] == "third")
            for stage in stages:
                winner[stage]["recording_sha256"] = "f" * 64
            with self.subTest(stages=stages):
                self.assertFalse(concurrent.matches_frozen_pool(proof, ranking, rows))

    def test_two_remaining_winners_do_not_establish_historical_pool_size(self):
        ranking = frozen()
        proof, rows = pool_receipts(ranking)
        del proof["selected_recordings"]
        self.assertFalse(concurrent.matches_frozen_pool(proof, ranking, rows))

    def test_invalid_full_pool_snapshot_cannot_be_reused(self):
        ranking = frozen(("first", "third", "fourth"), ("second",))
        proof, rows = pool_receipts(ranking)
        for edit in (
                lambda p: p.pop("selected_recordings"),
                lambda p: p["selected_recordings"].pop("transition_intensive"),
                lambda p: p["selected_recordings"]["tool_intensive"].pop(),
                lambda p: p["selected_recordings"]["tool_intensive"].reverse(),
                lambda p: p["selected_recordings"]["tool_intensive"][1].update(recording_sha256="f" * 64),
                lambda p: p["selected_recordings"]["tool_intensive"][1].update(instance_id="fourth")):
            invalid = deepcopy(proof)
            edit(invalid)
            with self.subTest(invalid=invalid):
                self.assertFalse(concurrent.matches_frozen_pool(invalid, ranking, rows))

    def test_original_30_case_witness_identifies_exact_pool_and_exact_proof(self):
        evidence = Path(__file__).resolve().parents[1] / "docs/evidence"
        original = json.loads((evidence / "followup07-initial-concurrent.json").read_text())
        ranking = json.loads((evidence / "followup07-initial-validation.json").read_text())["prior_selection"]
        draw = json.loads((evidence / "followup07-candidates.json").read_text())["candidates"]
        winners = {item["instance_id"]: item["recording_sha256"]
                   for group in original["selected_recordings"].values() for item in group}
        rows = []
        for candidate in draw:
            name = candidate["instance_id"]
            row = {"instance_id": name, "screening": "rejected", "replay": "pending"}
            if name in winners:
                receipt = {"ok": True, "instance_id": name, "recording_sha256": winners[name]}
                row.update(screening="accepted", replay="passed", record_verification=dict(receipt),
                           replay_verification=dict(receipt))
            rows.append(row)
        self.assertEqual((len(rows), len(winners)), (30, 6))
        ranking["candidates"] = rows
        proof = original["concurrent"]
        self.assertTrue(concurrent.matches_frozen_pool(proof, ranking, rows))
        self.assertFalse(concurrent.matches_frozen_pool(dict(proof, lost_events=1), ranking, rows))
        unobserved = ranking["tool_intensive"][1]
        self.assertNotIn(unobserved, [r["instance_id"] for r in proof["agents"]])
        for row in rows:
            if row["instance_id"] == unobserved:
                for stage in ("record_verification", "replay_verification"):
                    row[stage]["recording_sha256"] = "f" * 64
        self.assertFalse(concurrent.matches_frozen_pool(proof, ranking, rows))

    def test_archived_bytes_survive_interrupted_replacement_and_hash_conflicts(self):
        path = self.directory.with_suffix(".json")
        previous = b'{ "ok": true }\n\n'
        path.write_bytes(previous)
        archived = path.with_name("concurrent-verification-prior-" + sha256(previous).hexdigest() + ".json")
        new = {"ok": False}
        with self.assertRaisesRegex(OSError, "interrupted write"):
            concurrent.replace_concurrent_proof(path, new, Mock(side_effect=OSError("interrupted write")))
        self.assertEqual(path.read_bytes(), previous)
        self.assertEqual(archived.read_bytes(), previous)

        def replace(destination, result):
            pending = destination.with_suffix(".tmp")
            pending.write_text(json.dumps(result))
            pending.replace(destination)

        concurrent.replace_concurrent_proof(path, new, replace)
        self.assertEqual(json.loads(path.read_bytes()), new)
        self.assertEqual(archived.read_bytes(), previous)
        current = path.read_bytes()
        collision = path.with_name("concurrent-verification-prior-" + sha256(current).hexdigest() + ".json")
        collision.write_bytes(b"different archived bytes")
        with self.assertRaisesRegex(ValueError, "archive differs"):
            concurrent.replace_concurrent_proof(path, {"ok": True}, replace)
        self.assertEqual(path.read_bytes(), current)
        self.assertEqual(collision.read_bytes(), b"different archived bytes")


if __name__ == "__main__":
    unittest.main()
