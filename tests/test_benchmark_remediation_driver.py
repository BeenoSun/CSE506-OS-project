"""Exercise the paid-dispatch gates without credentials, privilege, or native processes."""
import argparse
import contextlib
import io
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_benchmark_cohort as cohort
from benchmark_protocol import CURRENT_PROFILE, LEGACY_PROFILE, PILOTS


class RemediationDriverTests(unittest.TestCase):
    def setUp(self):
        spool = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        mpl, astro, pytest = PILOTS
        self.inventory = [{"instance_id": i} for i in (astro, mpl, pytest, "sample__next-53")]
        self.args = argparse.Namespace(profile=LEGACY_PROFILE, phase="remediate", count=30)
        self.legacy = self.runner(spool, spool)
        self.revised = self.runner(spool, spool / "protocols" / CURRENT_PROFILE)
        for row in self.inventory[:3]:
            task = self.legacy.prepare(row["instance_id"]).task
            cohort.write(task / "status.json", {"instance_id": row["instance_id"], "phase": "feasibility",
                         "stage": "done", "screening": "rejected", "replay": "pending",
                         "reason": "no_observed_tools" if row["instance_id"] == pytest else "local_tool_guard_rejected",
                         "independent_grade": "accepted" if row["instance_id"] == mpl else "unresolved"})
        evidence = spool / "evidence"
        evidence.mkdir()
        self.control = evidence / "followup07-foreground-control.json"
        cohort.write(self.control, {"ok": True, "workflow_profile": CURRENT_PROFILE})
        self.enterContext(patch.object(cohort, "EVIDENCE", evidence))
        self.family = self.enterContext(patch.object(cohort, "PhaseRunner", return_value=self.revised))
        self.classify = self.enterContext(patch.object(cohort, "classify_local_rejection"))
        self.diagnostic = self.enterContext(patch.object(cohort, "diagnostic_replay", return_value={
            "instance_id": mpl, "original_workflow_valid": False, "eligible_for_ranking": False,
            "replay_transport": {"outbound_post_attempts": 0}}))
        self.applicability = Mock(return_value={"applicable": True})
        evidence_module = ModuleType("benchmark_remediation_evidence")
        evidence_module.remediation_evidence = self.applicability
        self.enterContext(patch.dict(sys.modules, {evidence_module.__name__: evidence_module}))
        self.dispatch = self.enterContext(patch.object(cohort, "phase_locked"))
        self.remainder = self.enterContext(patch.object(cohort, "complete_round", return_value=0))
        self.first = self.revised.prepare(mpl).task / "status.json"
        self.valid = {"stage": "done", "screening": "accepted", "replay": "passed",
                      "instance_id": mpl, "workflow_profile": CURRENT_PROFILE}

    @staticmethod
    def runner(spool, root):
        root.mkdir(parents=True, exist_ok=True)
        runner = Mock(root=root, spool=spool)

        def prepare(instance):
            task = root / "tasks" / instance
            task.mkdir(parents=True, exist_ok=True)
            return SimpleNamespace(instance=instance, task=task)

        runner.prepare.side_effect = prepare
        return runner

    def run_driver(self):
        return cohort.remediate(self.legacy, self.inventory, self.args)

    def test_original_interruption_or_unexplained_rejection_prevents_diagnostic_and_paid_work(self):
        path = self.legacy.prepare(PILOTS[2]).task / "status.json"
        original = cohort.read(path)
        for fields in ({"stage": "recording"}, {"stage": "stopped"}, {"reason": "provider_denial"},
                       {"screening": "pending"}, {"replay": "failed"}):
            with self.subTest(fields=fields):
                cohort.write(path, {**original, **fields})
                with self.assertRaisesRegex(cohort.TrialError, "original_feasibility_requires_review"):
                    self.run_driver()
                self.diagnostic.assert_not_called()
                self.dispatch.assert_not_called()
                self.remainder.assert_not_called()
        self.classify.assert_called_once()

    def test_completed_local_classification_and_positive_pilot_are_required_in_order(self):
        path = self.legacy.prepare(PILOTS[1]).task / "status.json"
        original = cohort.read(path)
        cohort.write(path, {**original, "stage": "stopped", "screening": "failed"})
        actions = []

        def classify(runner, paths, previous):
            self.assertIs(runner, self.legacy)
            self.assertEqual(paths.task, path.parent)
            previous.update(original)
            actions.append("classified")
            return True

        def diagnostic(runner):
            self.assertIs(runner, self.legacy)
            actions.append("offline")
            return self.diagnostic.return_value

        def applicability(root):
            self.assertEqual(root, self.legacy.root)
            actions.append("applicability")
            return self.applicability.return_value

        def pilot(args, order, runner):
            self.assertEqual((args.profile, args.phase, args.count), (CURRENT_PROFILE, "feasibility", 1))
            self.assertIs(runner, self.revised)
            self.assertEqual([r["instance_id"] for r in order[:3]], list(PILOTS))
            self.remainder.assert_not_called()
            actions.append("first")
            cohort.write(self.first, self.valid)
            return 0

        def remainder(runner, order, args):
            self.assertIs(runner, self.revised)
            self.assertEqual(order[0]["instance_id"], PILOTS[0])
            self.assertEqual(cohort.read(self.first), self.valid)
            actions.append("remainder")
            return 0

        self.classify.side_effect, self.diagnostic.side_effect = classify, diagnostic
        self.applicability.side_effect = applicability
        self.dispatch.side_effect, self.remainder.side_effect = pilot, remainder
        self.assertEqual(self.run_driver(), 0)
        self.assertEqual(actions, ["classified", "offline", "applicability", "first", "remainder"])
        self.dispatch.assert_called_once()
        self.assertEqual((self.args.profile, self.args.phase, self.args.count), (LEGACY_PROFILE, "remediate", 30))

    def test_excluded_recording_refusal_or_missing_offline_receipt_stops_before_revised_profile(self):
        self.diagnostic.side_effect = cohort.TrialError("no_matching_excluded_recording")
        with self.assertRaisesRegex(cohort.TrialError, "no_matching_excluded_recording"):
            self.run_driver()
        self.diagnostic.side_effect = None
        valid = self.diagnostic.return_value.copy()
        for changed in ({"replay_transport": {}}, {"replay_transport": {"outbound_post_attempts": False}},
                        {"replay_transport": {"outbound_post_attempts": 1}},
                        {"instance_id": PILOTS[1]}, {"eligible_for_ranking": True}):
            with self.subTest(changed=changed):
                self.diagnostic.return_value = {**valid, **changed}
                with self.assertRaisesRegex(cohort.TrialError, "diagnostic_offline_receipt_missing"):
                    self.run_driver()
        self.applicability.assert_not_called()
        self.dispatch.assert_not_called()
        self.remainder.assert_not_called()

    def test_absent_local_applicability_or_native_control_stops_before_revised_launch(self):
        self.applicability.return_value = {"applicable": False}
        with self.assertRaisesRegex(cohort.TrialError, "corrected_profile_applicability_unproven"):
            self.run_driver()
        self.assertEqual(cohort.read(self.legacy.root / "remediation-evidence.json"), {"applicable": False})
        self.applicability.return_value = {"applicable": True}
        for ok, profile in ((False, CURRENT_PROFILE), (True, LEGACY_PROFILE)):
            with self.subTest(ok=ok, profile=profile):
                cohort.write(self.control, {"ok": ok, "workflow_profile": profile})
                with self.assertRaisesRegex(cohort.TrialError, "corrected_profile_native_control_missing"):
                    self.run_driver()
        self.family.assert_not_called()
        self.dispatch.assert_not_called()
        self.remainder.assert_not_called()

    def test_failed_first_pilot_never_dispatches_remaining_cohort(self):
        self.dispatch.return_value = 1
        with self.assertRaisesRegex(cohort.TrialError, "corrected_profile_first_pilot_failed"):
            self.run_driver()
        self.dispatch.assert_called_once()
        self.remainder.assert_not_called()

    def test_cached_first_pilot_requires_positive_fresh_profile_receipt(self):
        for fields in ({"workflow_profile": LEGACY_PROFILE}, {"replay": "failed"},
                       {"replay": "pending"}, {"screening": "rejected"}):
            with self.subTest(fields=fields):
                cohort.write(self.first, {**self.valid, **fields})
                with self.assertRaisesRegex(cohort.TrialError, "corrected_profile_first_pilot_unvalidated"):
                    self.run_driver()
        self.dispatch.assert_not_called()
        self.remainder.assert_not_called()
        cohort.write(self.first, self.valid)
        self.assertEqual(self.run_driver(), 0)
        self.dispatch.assert_not_called()
        self.remainder.assert_called_once()
