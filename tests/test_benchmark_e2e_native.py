import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_e2e_launch import MAX_PACKET, NativeChild, pair, receive, remote_launch, send
from benchmark_e2e_native import EvaluationRunner, clean_checkout, replay_settings, run_trial, verification_site, verified_comparisons
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE
from run_benchmark_cohort import TrialError


class EvaluationNativeTests(unittest.TestCase):
    def test_heavy_calibration_window_requires_corrected_b1_session(self):
        heavy = "v2-heavy-cal-heavy-continuous-4-a1"
        runner = Mock(profile=NATIVE_PROFILE, protocol=STABLE_HOME_PROFILE)
        # A relative output path stops approved names at the next preflight check.
        cases = (
            (heavy, "B1", True, "private administrator-owned"),
            ("cal-shared-10-a1", "B1", False, "private administrator-owned"),
            (heavy, "B1", False, "require fresh v2 names"),
            (heavy, "B2", True, "invalid native evaluation trial"),
            (heavy, "B3", True, "invalid native evaluation trial"),
            ("v2-heavy-trial-a1", "B1", True, "invalid native evaluation trial"),
        )
        with patch("os.getuid", return_value=0), patch("os.geteuid", return_value=0):
            for name, policy, corrected, rejection in cases:
                with self.subTest(name=name, policy=policy, corrected=corrected):
                    with self.assertRaisesRegex(ValueError, rejection):
                        run_trial(runner, ["fixed-instance"], trial_id=name, policy=policy,
                                  workload_cpus=[2, 4], service_cpus=[0, 6], workers=4,
                                  directory=Path("relative"), calibration_window=True, reliability_v2=corrected)

    def test_real_descriptor_exchange_and_remote_wait_preserve_direct_child_times(self):
        left, right = pair()
        with left, tempfile.TemporaryFile() as prompt, tempfile.TemporaryFile() as native_out:
            prompt.write(b"fixed local issue")
            prompt.seek(0)
            native_out.write(b"example jsonl")
            native_out.seek(0)
            def respond():
                request, fd = receive(left, descriptor=True)
                with os.fdopen(fd, "rb") as f:
                    self.assertEqual(f.read(), b"fixed local issue")
                self.assertEqual(request, {"command": ["/mock/codex"], "env": {}})
                send(left, {"pid": 88, "started_ns": 200}, native_out.fileno())
                send(left, {"returncode": 0, "finished_ns": 400})
            responding = threading.Thread(target=respond)
            responding.daemon = True
            responding.start()
            child = remote_launch(right.detach(), ["/mock/codex"], {}, prompt)
            with child.stdout:
                self.assertEqual(child.stdout.read(), b"example jsonl")
            self.assertEqual(child.wait(2), 0)
            self.assertEqual(child.poll(), 0)
            self.assertEqual((child.pid, child.started_ns, child.finished_ns), (88, 200, 400))
            responding.join(2)
            self.assertFalse(responding.is_alive())

    def test_pidfd_notifications_deliver_real_exit_status_after_start(self):
        left, right = pair()
        with left, right:
            child = NativeChild.__new__(NativeChild)
            child.control = left
            started = time.monotonic_ns()
            with subprocess.Popen([sys.executable, "-I", "-c", "raise SystemExit(5)"]) as child.proc:
                child.reap(3)
            message = receive(right)
            self.assertEqual(message, {"returncode": 5, "finished_ns": child.finished_ns})
            self.assertLess(started, child.finished_ns)
            self.assertLessEqual(child.finished_ns, time.monotonic_ns())

    def test_refuses_unexpected_fd_and_truncated_control(self):
        left, right = pair()
        with left, right, tempfile.TemporaryFile() as f:
            send(left, {"ok": True}, f.fileno())
            with self.assertRaises(ValueError):
                receive(right)
            with self.assertRaises(ValueError):
                send(left, "x" * MAX_PACKET)
            left.sendmsg([b"{}"])
            with self.assertRaises(ValueError):
                receive(right, descriptor=True)

    @unittest.skipIf(os.getuid() == 0, "checkout evidence is produced by the ordinary workload owner")
    def test_initial_git_head_requires_a_clean_single_worktree_without_remotes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            def git(*args):
                return subprocess.check_output(["git", "-C", d, *args], stderr=subprocess.DEVNULL)
            git("init", "-q")
            git("-c", "user.name=Unit", "-c", "user.email=test@example.invalid", "commit", "--allow-empty",
                "--no-gpg-sign", "-qm", "fixture")
            head = git("rev-parse", "HEAD").decode().strip()
            clean_checkout(root, head)
            with self.assertRaises(ValueError):
                clean_checkout(root, "0" * 40)
            extra = root / "untracked"
            extra.touch()
            with self.assertRaises(ValueError):
                clean_checkout(root, head)
            extra.unlink()
            git("remote", "add", "origin", "/unused")
            with self.assertRaises(ValueError):
                clean_checkout(root, head)

    def test_offline_restore_fails_when_only_uncached_preparation_is_possible(self):
        with tempfile.TemporaryDirectory() as d:
            paths = Mock(state=Path(d) / "absent", tape=Path(d) / "tape", instance="frozen")
            with self.assertRaises(TrialError):
                EvaluationRunner.restore(Mock(), paths)

    def test_verification_projection_bounds_counts_and_never_serializes_private_data(self):
        proof = {"matching_model_requests": 4, "verified_initial_git_enrichments": 1,
                 "verified_patch_display_order_actions": 1, "verified_patch_display_order_exchanges": 3,
                 "private": "unpublishable"}
        self.assertEqual(verified_comparisons(proof), {k: v for k, v in proof.items() if k.startswith("verified_")})
        for key, value in (("verified_patch_display_order_exchanges", 5), ("verified_initial_git_enrichments", 2),
                           ("verified_patch_display_order_actions", True)):
            try:
                verified_comparisons({**proof, key: value})
            except ValueError as error:
                location = verification_site(error)
                self.assertEqual(location["module"], "benchmark_e2e_native")
                self.assertEqual(location["function"], "verified_comparisons")
                self.assertEqual(location["exception"], "ValueError")
                self.assertIsInstance(location["line"], int)
            else:
                self.fail("expected out-of-bounds count rejection")
        try:
            raise ValueError("/private/raw input")
        except ValueError as error:
            self.assertEqual(verification_site(error), {"exception": "ValueError"})

    def test_replay_settings_only_reuse_present_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            task = Path(d)
            tape = task / "record-relay" / "tape.json"
            tape.parent.mkdir()
            paths = Mock(instance="matplotlib__matplotlib-23987", task=task, tape=tape)
            self.assertNotIn("listing_proof", replay_settings(paths))
            (tape.parent / "tool-results.json").touch()
            for name in ("listing-proof.json", "listing-proof-2.json"):
                (task / name).touch()
            settings = replay_settings(paths)
            self.assertTrue(settings["compare_retained_directories"])
            self.assertEqual(settings["listing_proof"], task / "listing-proof-2.json")
            self.assertNotIn("listing_proof", replay_settings(Mock(instance="another", task=task, tape=tape)))


if __name__ == "__main__":
    unittest.main()
