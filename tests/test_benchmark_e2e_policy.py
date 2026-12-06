import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_policy as policy


def kernel(sequence=10, enabled=False):
    return {"state": "enabled" if enabled else "disabled", "switch_all": "0",
            "enable_seq": str(sequence), "root/ops": "agent_demo" if enabled else None}


class PolicyTests(unittest.TestCase):
    def arm(self, tag, directory="."):
        return policy.SchedulerArm(tag, directory, 1000, 30, 0)

    def test_b1_uses_no_loader_file_socket_or_process(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(policy, "state", return_value=kernel()), \
                patch.object(policy.subprocess, "Popen", side_effect=AssertionError("started a loader")):
            with self.arm("B1", tmp) as arm:
                self.assertIsNone(arm.runtime_socket)
                self.assertIsNone(arm.watch(123))
            self.assertTrue(arm.evidence["cleanup_ok"])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_baseline_detects_temporary_foreign_attach(self):
        with patch.object(policy, "state", side_effect=[kernel(), kernel(11), kernel(11)]):
            with self.assertRaisesRegex(RuntimeError, "generation"):
                with self.arm("B1"):
                    pass

    def test_existing_scheduler_is_never_stopped(self):
        with patch.object(policy, "state", return_value=kernel(11, True)), \
                patch.object(policy.subprocess, "Popen", side_effect=AssertionError("spawned")):
            with self.assertRaisesRegex(RuntimeError, "already|another"):
                with self.arm("B3"):
                    pass

    def test_class_without_kernel_ext_enrollment_fails(self):
        with patch.object(Path, "read_text", return_value="policy : 7\next.enabled : 0\n"), \
                patch.object(os, "sched_getscheduler", return_value=7), \
                patch.object(os, "sched_getaffinity", return_value={2}):
            self.assertFalse(policy.verify_task(123, "B3", [2])["ok"])

    def test_relay_cannot_be_ext_and_must_be_on_its_separate_cpu(self):
        with patch.object(Path, "read_text", return_value="policy : 0\next.enabled : 0\n"), \
                patch.object(os, "sched_getscheduler", return_value=0), \
                patch.object(os, "sched_getaffinity", return_value={6}):
            self.assertTrue(policy.verify_task(123, "B3", [6], service=True)["ok"])
            self.assertFalse(policy.verify_task(123, "B3", [2], service=True)["ok"])
            self.assertFalse(policy.verify_task(123, "B3", [6])["ok"])

    def test_attach_failure_stops_only_owned_loader_even_after_timeout(self):
        class Failure(policy.SchedulerArm):
            def _attach(self):
                self.process = Mock()
                self.process.poll.return_value = None
                self.process.wait.side_effect = [subprocess.TimeoutExpired("loader", 8), 0]
                raise ValueError("startup")
        with patch.object(policy, "state", return_value=kernel()):
            arm = Failure("B2", ".", 1000, 30, 0)
            with self.assertRaisesRegex(ValueError, "startup"):
                with arm:
                    pass
            arm.process.send_signal.assert_called_once_with(signal.SIGINT)
            arm.process.kill.assert_called_once()
            self.assertTrue(arm.evidence["cleanup_ok"])

    def test_reference_loader_receipts_and_zero_preference_off(self):
        directory = policy.ROOT / "docs/evidence/followup03"
        for tag in ("trial-1-off", "trial-6-off", "trial-3-refined", "trial-4-refined"):
            mode = tag.rsplit("-", 1)[1]
            with (directory / tag / "scheduler.jsonl").open() as stream:
                header = json.loads(stream.readline())
                policy.verify_attachment(header, mode)
                result = policy.summarize_loader(stream, mode)
            self.assertEqual(result["observations_per_window"], 2048)
            self.assertEqual(result["policy_accounting"]["policy_admissions"] == 0, mode == "off")
            with self.assertRaises(RuntimeError):
                policy.verify_attachment(dict(header, partial=False), mode)

    def test_reject_incomplete_accounting_and_b2_admission(self):
        rows = [{"type": "detached", "normal": True}, {"type": "stats", "stats": {"enqueue": 2, "policy_admissions": 1}},
                {"type": "policy_accounting", "complete": True, "enqueues": 2, "accounted_enqueues": 2,
                 "policy_admissions": 1, "traced_admissions": 1},
                {"type": "queue_depths", "samples": 2, "both_nonempty": 0, "read_errors": 0, "max": {}, "timing": {}}]
        def receipt(mode):
            return policy.summarize_loader(io.StringIO("".join(json.dumps(row) + "\n" for row in rows)), mode)
        self.assertEqual(receipt("refined")["policy_accounting"]["traced_admissions"], 1)
        with self.assertRaises(RuntimeError):
            receipt("off")
        rows[2]["complete"] = False
        with self.assertRaises(RuntimeError):
            receipt("refined")

    def test_hook_follows_native_intent_and_preserves_native_guard_state(self):
        import restricted_hook
        row = {"event": "PreToolUse", "guard": {"decision": "allow", "reason": "ok"}}
        st = {"models": [], "native_intent": {"key": "item-key"}}
        with patch.object(restricted_hook, "publish_policy") as publish, \
                patch.object(restricted_hook, "change_phase") as phase:
            policy.publish_hook(row, st, "/tmp/unused-example")
            self.assertEqual(st["e2e_scheduler"]["tool"], "item-key")
            self.assertEqual(st["native_intent"], {"key": "item-key"})
            publish.assert_called_once()
            phase.assert_called_once()
            st["native_intent"] = None
            row["event"] = "PreModelRequest"
            policy.publish_hook(row, st, "/tmp/unused-example")
            self.assertIsNone(st["e2e_scheduler"]["tool"])
            self.assertEqual(publish.call_args.args[0]["event"], "PreModelRequest")

    def test_unpinned_executable_rejected_before_execution(self):
        with tempfile.NamedTemporaryFile() as arbitrary:
            with self.assertRaisesRegex(ValueError, "unrecognized"):
                policy.sealed_loader(arbitrary.name)

    @unittest.skipUnless(Path("/proc/self/sched").exists() and os.getuid() != 0, "non-root Linux worker test")
    def test_real_nonroot_ordinary_worker_and_no_load_control(self):
        cpus = sorted(os.sched_getaffinity(0))[:2]
        uid, gid = os.getuid(), os.getgid()
        with policy.BackgroundWorkers("B1", cpus, 0, uid, gid, 5) as empty:
            self.assertEqual(empty.pids, [])
        with policy.BackgroundWorkers("B1", cpus, 1, uid, gid, 5) as workers:
            self.assertEqual(len(workers.pids), 1)
            self.assertEqual(workers.evidence[0]["affinity"], cpus)
            self.assertTrue(workers.evidence[0]["enrollment"]["ok"])
            time.sleep(0.03)
        self.assertGreater(workers.evidence[0]["cpu_ns"], 0)
        self.assertTrue(workers.evidence[0]["stopped_by_driver"])


if __name__ == "__main__":
    unittest.main()
