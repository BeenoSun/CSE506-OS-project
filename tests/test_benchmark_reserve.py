"""Exercise reserve admission using the published draws and temporary, offline receipts."""

import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import benchmark_reserve as reserve
from benchmark_concurrent_replay import selected_pair
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT, candidates_in_order
from select_benchmark_trajectories import rank_candidates


class ReserveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.evidence = self.root / "evidence"
        self.reports = self.root / "reports"
        self.evidence.mkdir()
        self.reports.mkdir()
        for name in ("followup07-candidates.json", "followup07-reserve-candidates.json"):
            shutil.copyfile(ROOT / "docs/evidence" / name, self.evidence / name)
        self.protocol = STABLE_HOME_PROFILE
        self.ready = Mock()
        self.lanes = [(0, 2), (4, 6), (8, 10)]

    def snapshot(self, count=30, accepted_positions=(1, 2, 3, 4)):
        rows = []
        candidates = reserve.draw(self.evidence, count)["candidates"]
        ordered = candidates_in_order(candidates, NATIVE_PROFILE)
        lanes = {row["instance_id"]: self.lanes[i % len(self.lanes)] for i, row in enumerate(ordered)}
        for candidate in candidates:
            position = candidate["position"]
            instance = candidate["instance_id"]
            client, relay = lanes[instance]
            row = {"instance_id": instance, "stage": "done", "phase": "feasibility" if position < 4 else "screening",
                   "client_cpu": client, "relay_cpu": relay, "native_home_layout": STABLE_NATIVE_HOME_LAYOUT,
                   "workflow_profile": NATIVE_PROFILE, "protocol_profile": self.protocol,
                   "screening": "rejected", "replay": "pending", "independent_grade": "unresolved"}
            if position in accepted_positions:
                receipt = {"ok": True, "instance_id": instance,
                           "recording_sha256": hashlib.sha256(instance.encode()).hexdigest()}
                row.update(screening="accepted", replay="passed", independent_grade="accepted",
                           independent_replay_grade="accepted", tool_cpu_ns=position,
                           wall_ns=1000, llm_to_tool=1, tool_to_llm=1,
                           record_verification=receipt, replay_verification=receipt.copy())
            rows.append(row)
        return {"protocol_profile": self.protocol, "candidates": rows, "selection": rank_candidates(rows)}

    def admit(self, through, snapshot):
        return reserve.admit(self.evidence, self.reports, self.protocol, through, snapshot,
                             check_ready=self.ready, group=os.getgid(), lanes=self.lanes)

    def test_coordinator_rechecks_only_new_private_sources_as_login_user(self):
        runner = Mock(root=self.root, reports=self.reports, protocol=self.protocol, jobs=self.root / "jobs")
        runner.account.pw_uid, runner.account.pw_gid = os.getuid(), os.getgid()
        runner.account.pw_dir = str(self.root)
        snap = Mock(return_value=self.snapshot())
        with patch.object(reserve.subprocess, "run") as verify:
            verify.return_value.returncode = 1
            with self.assertRaisesRegex(reserve.ReserveError, "sources_or_grading_pins"):
                reserve.coordinator_inventory(runner, self.evidence, 40, snap, self.lanes)
            self.assertFalse((self.reports / "reserve-40").exists())
            verify.return_value.returncode = 0
            expanded = reserve.coordinator_inventory(runner, self.evidence, 40, snap, self.lanes)
            command = verify.call_args.args[0]
            self.assertEqual(command[-7:], ["--verify-only", "--first", "31", "--last", "40", "--reserve-through", "40"])
            self.assertEqual(verify.call_args.kwargs["user"], os.getuid())
            self.assertEqual(verify.call_args.kwargs["extra_groups"], [])
            self.assertEqual(verify.call_args.kwargs["stdout"], reserve.subprocess.DEVNULL)
            verify.reset_mock()
            snap.reset_mock()
            self.assertEqual(reserve.coordinator_inventory(runner, self.evidence, None, snap, self.lanes), expanded)
            verify.assert_not_called()
            snap.assert_not_called()
            with self.assertRaisesRegex(reserve.ReserveError, "cpu_lanes_differ"):
                reserve.coordinator_inventory(runner, self.evidence, None, snap, self.lanes[:1])

    def test_pinned_draw_bytes_and_exact_prefix(self):
        initial = self.evidence / "followup07-candidates.json"
        original = initial.read_bytes()
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         "8a1edb5265bb4a2867856609fa028a6c30c839e10f91a827dab6ab8d13f613ae")
        expanded = reserve.draw(self.evidence, 50)
        for count in (30, 40, 50):
            with self.subTest(count=count):
                self.assertEqual(reserve.draw(self.evidence, count)["candidates"],
                                 expanded["candidates"][:count])
        self.assertEqual(reserve.active_draw(self.evidence, self.reports, self.protocol),
                         json.loads(original))
        self.assertEqual(list(self.reports.iterdir()), [])
        for name in ("followup07-candidates.json", "followup07-reserve-candidates.json"):
            with self.subTest(tamper=name):
                path = self.evidence / name
                old = path.read_bytes()
                path.write_bytes(old + b" ")
                with self.assertRaises(reserve.ReserveError):
                    reserve.draw(self.evidence, 50)
                path.write_bytes(old)

    def test_admission_preserves_inputs_history_and_old_recordings(self):
        draw = reserve.draw(self.evidence, 50)
        initial = self.evidence / "followup07-candidates.json"
        old_bytes = initial.read_bytes()
        tape = self.root / "tasks/old-task/record-relay/tape.json"
        tape.parent.mkdir(parents=True)
        tape.write_bytes(b"original private tape")
        ledger = self.root / "budget/usage.jsonl"
        ledger.parent.mkdir()
        ledger.write_bytes(b"previous settled usage\n")
        before = self.snapshot()
        rows = {r["instance_id"]: r for r in before["candidates"]}
        before["concurrent"] = {"ok": True, "agents": [
            {"instance_id": i, "recording_sha256": rows[i]["record_verification"]["recording_sha256"]}
            for i in selected_pair(before["selection"])]}
        after = self.admit(40, before)
        self.assertEqual(after["candidates"], draw["candidates"][:40])
        self.ready.assert_called_once_with(draw["candidates"][30:40])
        archive = self.reports / "reserve-40"
        self.assertEqual(json.loads((archive / "inventory.json").read_bytes()), after)
        for name, obj in (("previous-snapshot.json", before), ("previous-selection.json", before["selection"]),
                          ("previous-concurrent.json", before["concurrent"])):
            self.assertEqual(json.loads((archive / name).read_bytes()), obj)
        self.assertEqual(reserve.active_draw(self.evidence, self.reports, self.protocol), after)
        reserve.verify_active_lanes(self.reports, 40, self.lanes)
        with self.assertRaises(reserve.ReserveError):
            reserve.verify_active_lanes(self.reports, 40, list(reversed(self.lanes)))
        self.ready.reset_mock()
        self.assertEqual(self.admit(40, before), after)
        self.ready.assert_not_called()

        more = self.snapshot(40, accepted_positions=(1, 2, 3, 4, 31))
        self.assertNotEqual(more["selection"]["median_C"], before["selection"]["median_C"])
        final = self.admit(50, more)
        self.ready.assert_called_once_with(draw["candidates"][40:50])
        self.assertEqual(final, draw)
        self.assertEqual(reserve.active_draw(self.evidence, self.reports, self.protocol), draw)
        self.assertEqual(json.loads((archive / "previous-snapshot.json").read_bytes()), before)
        self.assertEqual(json.loads((self.reports / "reserve-50/previous-snapshot.json").read_bytes()), more)
        self.assertEqual(tape.read_bytes(), b"original private tape")
        self.assertEqual(ledger.read_bytes(), b"previous settled usage\n")
        self.assertEqual(initial.read_bytes(), old_bytes)
        with self.assertRaises(reserve.ReserveError):
            self.admit(40, more)

    def test_direct_extension_and_preparation_failure_are_atomic(self):
        before = self.snapshot()
        self.ready.side_effect = RuntimeError("missing pinned image")
        with self.assertRaises((RuntimeError, reserve.ReserveError)):
            self.admit(50, before)
        self.assertEqual(list(self.reports.iterdir()), [])
        self.ready.side_effect = None
        self.ready.reset_mock()
        expected = reserve.draw(self.evidence, 50)
        self.assertEqual(self.admit(50, before), expected)
        self.ready.assert_called_once_with(expected["candidates"][30:50])

    def test_interrupted_publish_keeps_previous_inventory_and_retry_succeeds(self):
        original = reserve.draw(self.evidence, 30)
        before = self.snapshot()
        with patch.object(reserve, "fsync_dir", side_effect=OSError("disk sync failed")):
            with self.assertRaises(OSError):
                self.admit(40, before)
        self.assertEqual(list(self.reports.iterdir()), [])
        self.assertEqual(reserve.active_draw(self.evidence, self.reports, self.protocol), original)
        self.assertEqual(self.admit(40, before), reserve.draw(self.evidence, 40))

    def test_conflicting_admission_is_detected_on_resume(self):
        self.admit(40, self.snapshot())
        manifest = self.reports / "reserve-40/inventory.json"
        manifest.chmod(0o640)
        manifest.write_bytes(manifest.read_bytes() + b" ")
        with self.assertRaises(reserve.ReserveError):
            reserve.active_draw(self.evidence, self.reports, self.protocol)

    def test_reject_incomplete_gate_wrong_configuration_or_sufficient_quota(self):
        base = self.snapshot()
        pending = copy.deepcopy(base)
        pending["candidates"][-1].update(stage="new", screening="pending")
        stopped = copy.deepcopy(base)
        stopped["candidates"][-1].update(stage="stopped", screening="failed")
        wrong_protocol = copy.deepcopy(base)
        wrong_protocol["protocol_profile"] = NATIVE_PROFILE
        wrong_workflow = copy.deepcopy(base)
        wrong_workflow["candidates"][0]["workflow_profile"] = "foreground-shell-v2"
        wrong_home = copy.deepcopy(base)
        wrong_home["candidates"][0]["native_home_layout"] = "old-layout"
        wrong_lane = copy.deepcopy(base)
        wrong_lane["candidates"][0]["client_cpu"] += 1
        reordered = copy.deepcopy(base)
        reordered["candidates"].reverse()
        provisional = copy.deepcopy(base)
        provisional["candidates"][0].update(stage="graded", replay="pending")
        for label, snapshot in (("pending", pending), ("stopped", stopped), ("protocol", wrong_protocol),
                                ("workflow", wrong_workflow), ("home", wrong_home), ("lanes", wrong_lane), ("identity", reordered),
                                ("provisional", provisional), ("no pilot", self.snapshot(30, (4, 5))),
                                ("complete quotas", self.snapshot(30, range(1, 13)))):
            with self.subTest(case=label):
                snapshot.pop("selection")
                with self.assertRaises(reserve.ReserveError):
                    self.admit(40, snapshot)
        base["selection"]["median_C"] = "9999"
        with self.assertRaises(reserve.ReserveError):
            self.admit(40, base)
        self.ready.assert_not_called()
        self.assertEqual(list(self.reports.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
