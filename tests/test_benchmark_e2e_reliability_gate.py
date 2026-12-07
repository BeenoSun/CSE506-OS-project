"""Exercise the reliability protocol gates before any filesystem, scheduler or network operation."""
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_native as native
import benchmark_native_fidelity as fidelity
import benchmark_relay as relay
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE


class ReachedSetup(Exception):
    """Argument checks have passed; never start a relay or install a scheduler during these tests."""


INSTANCE = "pytest-dev__pytest-9359"


def relay_args(mode, profile, *, reliability=True, initial=True):
    args = ["--mode", mode, "--workflow-profile", profile, "--instance", INSTANCE,
            "--tape", "/private/fixture/tape.json", "--ready", "/private/fixture/ready.json",
            "--journal", "/private/fixture/journal.jsonl", "--workspace", "/private/fixture/workspace",
            "--cpu", "0", "--max-requests", "1"]
    if reliability:
        args.append("--reliability-v2")
    if initial:
        args.extend(["--initial-git-head", "a" * 40])
    if mode == "record":
        # Supplying syntactically valid descriptor numbers must never select the paid path.
        args.extend(["--api-key-fd", "40", "--api-budget-ledger-fd", "41"])
    return args


class ReliabilityGateTests(unittest.TestCase):
    def test_ordinary_exact_replay_publishes_zero_followup09_projections(self):
        receipt = dict(followup09=True, reliability_v2=True, matching_model_requests=11, matching_shell_actions=7)
        totals = native.verified_comparisons(receipt)
        self.assertEqual((totals["verified_followup09_actions"], totals["verified_followup09_exchanges"]), (0, 0))
        with self.assertRaises(ValueError):
            native.verified_comparisons(dict(receipt, verified_followup09_actions=8))

    def test_followup09_transport_rejects_unmeasured_or_paid_modes(self):
        for mode, v2, header, admitted in (("replay", True, True, True),
                                           ("replay", False, True, False),
                                           ("replay", True, False, False),
                                           ("record", True, True, False)):
            with self.subTest(mode=mode, v2=v2, header=header):
                args = [*relay_args(mode, NATIVE_PROFILE, reliability=v2, initial=header), "--followup09"]
                with (patch.object(relay, "protect_api_relay", side_effect=AssertionError),
                      patch.object(relay.os, "umask", side_effect=ReachedSetup) as setup,
                      redirect_stderr(StringIO()), self.assertRaises(ReachedSetup if admitted else SystemExit)):
                    relay.main(args)
                self.assertEqual(setup.called, admitted)

    def test_followup09_keeps_clean_and_diagnostic_sessions_disjoint(self):
        runner = SimpleNamespace(protocol=STABLE_HOME_PROFILE, profile=NATIVE_PROFILE)
        for name, v2, enabled, trace, admitted in (
                ("v2-old", True, True, False, False), ("v2-f09-run", True, False, False, False),
                ("v2-f09-run", False, True, False, False), ("v2-f09-run", True, True, False, True),
                ("v2-f09-run", True, True, True, False), ("v2-f09-diag-test", True, True, False, False),
                ("v2-f09-diag-test", True, True, True, True)):
            with self.subTest(name=name, v2=v2, enabled=enabled, trace=trace):
                with (patch.object(native.os, "getuid", return_value=0),
                      patch.object(native.os, "geteuid", return_value=0),
                      patch.object(native.Path, "resolve", side_effect=ReachedSetup) as setup,
                      self.assertRaises(ReachedSetup if admitted else ValueError)):
                    native.run_trial(runner, [INSTANCE], trial_id=name, policy="B1", workload_cpus=[1, 2],
                                     service_cpus=[3], workers=4, directory="/private/fixture/new",
                                     reliability_v2=v2, followup09=enabled, followup09_diagnostics=trace)
                self.assertEqual(setup.called, admitted)

    def test_pair_verification_requires_an_explicit_evaluation_before_reading_the_tape(self):
        fields = dict.fromkeys(("record_journal", "replay_journal", "record_client", "replay_client",
                                "record_hooks", "replay_hooks", "record_grade", "replay_grade"))
        for enabled, evaluation, admitted in ((True, None, False), (1, {}, False), (False, None, True),
                                              (True, {"policy": "B1"}, True)):
            with self.subTest(enabled=enabled, evaluation=evaluation):
                with (patch.object(fidelity, "read_tape_with_digest", side_effect=ReachedSetup) as tape,
                      self.assertRaises(ReachedSetup if admitted else ValueError)):
                    fidelity.verify_pair(INSTANCE, "/private/fixture/tape.json", evaluation=evaluation,
                                         reliability_v2=enabled, **fields)
                if admitted:
                    tape.assert_called_once()
                else:
                    tape.assert_not_called()

    def test_relay_refuses_record_legacy_and_unattested_replay_before_setup(self):
        for mode, profile, initial in (("record", NATIVE_PROFILE, False), ("replay", "legacy", False),
                                       ("replay", NATIVE_PROFILE, False)):
            with self.subTest(mode=mode, profile=profile, initial=initial):
                error = StringIO()
                with (patch.object(relay, "protect_api_relay", side_effect=ReachedSetup) as paid,
                      patch.object(relay.os, "umask", side_effect=ReachedSetup) as setup,
                      redirect_stderr(error), self.assertRaises(SystemExit) as exit_status):
                    relay.main(relay_args(mode, profile, initial=initial))
                self.assertEqual(exit_status.exception.code, 2)
                self.assertNotIn("unrecognized arguments", error.getvalue())
                paid.assert_not_called()
                setup.assert_not_called()

    def test_native_replay_explicitly_opts_in_and_keeps_credentials_out(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                args = relay_args("replay", NATIVE_PROFILE, reliability=enabled)
                with (patch.object(relay, "protect_api_relay", side_effect=AssertionError) as paid,
                      patch.object(relay.os, "umask", side_effect=ReachedSetup) as setup,
                      self.assertRaises(ReachedSetup)):
                    relay.main(args)
                setup.assert_called_once()
                paid.assert_not_called()
        with (patch.object(relay, "protect_api_relay", side_effect=AssertionError) as paid,
              patch.object(relay.os, "umask", side_effect=AssertionError) as setup,
              redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exit_status):
            relay.main([*relay_args("replay", NATIVE_PROFILE), "--api-key-fd", "40"])
        self.assertEqual(exit_status.exception.code, 2)
        paid.assert_not_called()
        setup.assert_not_called()

    def test_native_trial_uses_disjoint_names_and_preserves_existing_policy_gates(self):
        runner = SimpleNamespace(protocol=STABLE_HOME_PROFILE, profile=NATIVE_PROFILE)
        checks = [("shared-mixed-1", False, "B1", True), ("shared-mixed-1", True, "B1", False),
                  ("v2-shared-mixed-1", False, "B1", False), ("v2-shared-mixed-1", True, "unknown", False)]
        checks.extend(("v2-shared-mixed-1", True, policy, True) for policy in ("B1", "B2", "B3"))
        for name, enabled, policy, admitted in checks:
            with self.subTest(name=name, enabled=enabled, policy=policy):
                with (patch.object(native.os, "getuid", return_value=0),
                      patch.object(native.os, "geteuid", return_value=0),
                      patch.object(native.Path, "resolve", side_effect=ReachedSetup) as setup,
                      self.assertRaises(ReachedSetup if admitted else ValueError)):
                    native.run_trial(runner, [INSTANCE], trial_id=name, policy=policy,
                                     workload_cpus=[1, 2], service_cpus=[3], workers=0,
                                     directory="/private/fixture/new", reliability_v2=enabled)
                if admitted:
                    setup.assert_called_once()
                else:
                    setup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
