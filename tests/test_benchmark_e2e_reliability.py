"""Exercise the corrected campaign using in-memory native receipts and the published frozen design."""
from collections import Counter
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from benchmark_e2e_design import analyze
import benchmark_e2e_reliability as reliability
from benchmark_e2e_reliability import VALIDATION, assignment, execute_reliability, new_campaign, validate_snapshot
import run_benchmark_e2e as cli


SOURCE = ROOT / "docs/evidence/followup08/snapshot.json"
SOURCE_SHA = "ca7891bcac698756fcd35f6444989b24f5e9a7365a783530aef3b669f941aa9f"
PROTOCOL = "1a" * 32
PRIORITY = {"pytest-dev__pytest-9359", "matplotlib__matplotlib-23987"}


class CampaignFixture:
    """Dispatch only synthetic callbacks. Active intents and returned receipts use the production interface."""
    def __init__(self, original):
        self.state = new_campaign(original, protocol_sha256=PROTOCOL)
        self.measured = {row["trial_id"]: row for row in original["trials"]}
        self.validation = self.measured["r1-mixed-high-B1"]
        self.calls = []
        self.mutate = lambda receipt, descriptor, is_validation: None
        self.stop = lambda state: False
        self.checkpoint = None

    def run(self, descriptor, ids, setting):
        trial_id = descriptor["trial_id"]
        is_validation = trial_id not in self.measured
        self.calls.append((trial_id, descriptor["attempt"], list(ids), setting["name"]))
        receipt = self.validation if is_validation else self.measured[trial_id]
        result = {k: deepcopy(receipt[k]) for k in
                  ("ok", "agents", "pressure", "cleanup", "policy_evidence", "observer", "background")}
        result["reliability_v2"] = True
        self.mutate(result, descriptor, is_validation)
        return result

    def save(self, state):
        if self.stop(state):
            self.checkpoint = deepcopy(state)
            raise KeyboardInterrupt

    def drive(self):
        return execute_reliability(self.state, self.save, self.run)

    def restart(self):
        if self.checkpoint is not None:
            self.state = self.checkpoint
            self.checkpoint = None
        self.stop = lambda state: False
        return self.drive()


class ReliabilityCampaignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = SOURCE.read_bytes()
        if hashlib.sha256(data).hexdigest() != SOURCE_SHA:
            raise AssertionError("Follow-up 08 historical source changed")
        cls.original = json.loads(data)

    def test_new_campaign_preserves_original_and_starts_without_comparison_outcomes(self):
        before = deepcopy(self.original)
        fixture = CampaignFixture(self.original)
        s = fixture.state
        self.assertEqual(self.original, before)
        for key in ("host", "design", "freeze", "characterization", "shared_core"):
            self.assertEqual(s[key], self.original[key])
        self.assertEqual(s["reliability"]["source_sha256"], SOURCE_SHA)
        self.assertEqual(s["reliability"]["protocol_sha256"], PROTOCOL)
        self.assertEqual(s["reliability"]["version"], 2)
        self.assertEqual(s["reliability"]["validation"], [])
        self.assertEqual(s["trials"], [])
        self.assertEqual(s["prior_attempts"], [])
        self.assertIsNone(s["active"])
        validate_snapshot(s, self.original, PROTOCOL)

    def test_public_plan_cannot_dispatch_a_native_campaign(self):
        output = io.StringIO()
        with (patch.object(sys, "argv", ["run_benchmark_e2e.py", "--plan", "--reliability-v2"]),
              patch.object(cli, "topology", return_value=self.original["host"]),
              patch.object(cli, "native_factory", side_effect=AssertionError("planning dispatched native work")),
              patch.object(cli, "campaign", side_effect=AssertionError("planning ran the campaign")),
              redirect_stdout(output)):
            self.assertEqual(cli.main(), 0)
        planned = json.loads(output.getvalue())
        self.assertEqual(len(planned["design"]["order"]), 54)
        self.assertEqual(planned["freeze"], self.original["freeze"])
        self.assertEqual(planned["reliability"]["validation"], [])
        self.assertEqual(planned["reliability"]["source_sha256"], SOURCE_SHA)

    def test_dispatch_keeps_preexisting_witnesses_and_separates_private_run_directories(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "base.git").mkdir()
            for filename in ("dataset.json", "prompt.txt", "tape.json"):
                (root / filename).touch()
            witnesses = root / "private/shared-two-patch-witnesses"
            witnesses.mkdir(parents=True)
            fixture = CampaignFixture(self.original)
            state = fixture.state
            inventories = [{"instance_id": r["instance_id"], "base_commit": "a" * 40}
                           for group in state["design"]["pool"].values() for r in group]
            with (patch.object(cli, "OUTPUT", root),
                  patch("benchmark_grader.candidate_inventory", return_value={"candidates": inventories}),
                  patch("benchmark_e2e_native.EvaluationRunner") as runner,
                  patch("benchmark_e2e_native.run_trial", return_value={"ok": True, "reliability_v2": True}) as run,
                  patch("benchmark_e2e_witness.freeze_witnesses") as reuse,
                  patch("benchmark_e2e_reliability.protocol_digest", return_value=PROTOCOL)):
                runner.return_value.prepare.return_value = SimpleNamespace(state=root, tape=root / "tape.json")
                dispatch, freeze, _, _ = cli.native_factory(SimpleNamespace(), state["host"],
                                                             shared=True, reliability_v2=True)
                qualification = state["shared_core"]["qualification"]
                freeze(qualification)
                sources, correct_witnesses = reuse.call_args.args[1:]
                self.assertEqual(correct_witnesses, witnesses)
                self.assertTrue(all(p.parent == root / "private" and p.name.startswith("qualify-patches-")
                                    for p, _ in sources))
                for desc in (VALIDATION, *state["design"]["order"][:2]):
                    intent = assignment(state, desc, 1)
                    dispatch(intent, intent["assigned_ids"], state["freeze"][desc["contention"]])
                    options = run.call_args.kwargs
                    self.assertEqual(options["qualified_patch_directory"], witnesses)
                    self.assertEqual(options["directory"], root / "reliability-v2/private" / intent["session_id"])
                    self.assertIs(options["capture_patch_originals"], False)
                    self.assertIs(options["reliability_v2"], True)
                diagnose, *_ = cli.native_factory(SimpleNamespace(), state["host"], shared=True, diagnose_reliability=True)
                session = "v2-diagnose-mixed-high-a1"
                record = {"session_id": session, "policy": "B1"}
                run.return_value = {"diagnose_reliability": True, "matplotlib_exchange6_original_verified": False,
                                    "ok": False, "agents": [{"fixture": "private-receipt"}]}
                with patch.object(cli, "write") as write_private:
                    diagnose(record, state["design"]["compositions"]["mixed"], state["freeze"]["high"])
                opt = run.call_args.kwargs
                private = root / "reliability-diagnostics/private" / session
                self.assertEqual(opt["directory"], private)
                self.assertEqual(opt["qualified_patch_directory"], witnesses)
                self.assertIs(opt["diagnose_reliability"], True)
                self.assertIs(opt["reliability_v2"], False)
                write_private.assert_called_once_with(private / "diagnostic-trial.json", run.return_value)
                with self.assertRaises(ValueError):
                    diagnose(dict(record, session_id="v2-diagnose-mixed-high-a3"), [], state["freeze"]["high"])

    def test_concurrent_priority_validation_then_all_54_new_counterbalanced_attempts(self):
        f = CampaignFixture(self.original)
        f.drive()
        s = f.state
        validate_snapshot(s, self.original, PROTOCOL)
        introduced, *measured = f.calls
        self.assertEqual(introduced[:2], ("validate-mixed-high", 1))
        self.assertEqual(introduced[2:], (s["design"]["compositions"]["mixed"], s["freeze"]["high"]["name"]))
        self.assertTrue(PRIORITY <= set(introduced[2]))
        self.assertEqual(len(set(introduced[2])), 5)
        self.assertEqual(len(s["reliability"]["validation"]), 1)
        self.assertEqual(s["reliability"]["validation"][0]["policy"], "B1")
        self.assertIs(s["reliability"]["validation"][0]["priority_validated"], True)
        self.assertEqual([r[0] for r in measured], [d["trial_id"] for d in s["design"]["order"]])
        self.assertEqual([r["trial_id"] for r in s["trials"]], [r[0] for r in measured])
        self.assertTrue(all(attempt == 1 for _, attempt, _, _ in measured))
        cells = Counter((t["composition"], t["contention"], t["policy"]) for t in s["trials"])
        self.assertEqual((len(cells), set(cells.values())), (18, {3}))
        for t in s["reliability"]["validation"] + s["trials"]:
            self.assertEqual(t["assigned_ids"], s["design"]["compositions"][t["composition"]])
            self.assertEqual(t["setting"], s["freeze"][t["contention"]]["name"])
            self.assertEqual(t["protocol_sha256"], PROTOCOL)
            self.assertEqual(t["session_id"], f"v2-{t['trial_id'].replace('_', '-')}-a{t['attempt']}")
        analysis = analyze(s["trials"], groups=s["design"]["compositions"])
        failed = {t["trial_id"] for t in s["trials"] if not t["ok"]}
        self.assertTrue(failed)
        self.assertTrue(failed.isdisjoint({t["trial_id"] for t in analysis["individuals"] + analysis["makespans"]}))
        self.assertEqual(len(analysis["makespans"]), 54 - len(failed))
        calls = list(f.calls)
        f.restart()
        self.assertEqual(f.calls, calls)

    def test_validation_never_combines_priority_successes_across_separate_attempts(self):
        f = CampaignFixture(self.original)
        priority = sorted(PRIORITY)
        def fail_different_priority(receipt, desc, validation):
            self.assertTrue(validation)
            target = priority[(len(f.calls) - 1) % 2]
            next(a for a in receipt["agents"] if a["instance_id"] == target).update(ok=False, replay_ok=False)
            receipt.update(ok=False, reason="native_workflow_failed")
        f.mutate = fail_different_priority
        f.drive()
        self.assertEqual(len(f.calls), 2)
        self.assertEqual(len(f.state["reliability"]["validation"]), 2)
        self.assertEqual(f.state["state"], "validation_failed")
        self.assertEqual(f.state["trials"], [])
        f.restart()
        self.assertEqual(len(f.calls), 2)
        validate_snapshot(f.state, self.original, PROTOCOL)

    def test_unrelated_divergence_does_not_hide_verified_priority_work_or_whole_trial_outcome(self):
        f = CampaignFixture(self.original)
        def fail_unrelated(receipt, descriptor, is_validation):
            if is_validation:
                other = next(a for a in receipt["agents"] if a["instance_id"] not in PRIORITY)
                other.update(ok=False, replay_ok=False)
                receipt["ok"] = False
        f.mutate = fail_unrelated
        f.drive()
        validation, = f.state["reliability"]["validation"]
        self.assertIs(validation["ok"], False)
        self.assertIs(validation["priority_validated"], True)
        self.assertEqual(len(f.state["trials"]), 54)

    def test_disjoint_agent_lifetimes_cannot_prove_concurrent_priority_validation(self):
        f = CampaignFixture(self.original)
        def separate_times(receipt, descriptor, is_validation):
            self.assertTrue(is_validation)
            first, second = [a for a in receipt["agents"] if a["instance_id"] in PRIORITY]
            duration = second["finished_ns"] - second["started_ns"]
            second["started_ns"] = first["finished_ns"] + 1
            second["finished_ns"] = second["started_ns"] + duration
        f.mutate = separate_times
        f.drive()
        self.assertEqual([r["priority_validated"] for r in f.state["reliability"]["validation"]], [False, False])
        self.assertEqual(f.state["trials"], [])

    def test_interrupted_active_trial_gets_separate_attempt_and_evidence(self):
        f = CampaignFixture(self.original)
        target = f.state["design"]["order"][1]["trial_id"]
        f.stop = lambda s: (s["active"] or {}).get("trial_id") == target
        with self.assertRaises(KeyboardInterrupt):
            f.drive()
        self.assertEqual(len(f.checkpoint["trials"]), 1)
        f.restart()
        self.assertEqual([(r["trial_id"], r["attempt"], r["reason"]) for r in f.state["prior_attempts"]],
                         [(target, 1, "interrupted")])
        self.assertEqual(len(f.state["trials"]), 54)
        self.assertEqual(f.state["trials"][1]["attempt"], 2)
        self.assertEqual(len(f.state["reliability"]["validation"]), 1)
        validate_snapshot(f.state, self.original, PROTOCOL)

    def test_infrastructure_recovery_retains_every_attempt_without_rerunning_completed_trials(self):
        for during_validation in (True, False):
            with self.subTest(validation=during_validation):
                f = CampaignFixture(self.original)
                target = f.state["design"]["order"][1]["trial_id"]
                def fail_once(receipt, desc, validation):
                    chosen = validation if during_validation else desc["trial_id"] == target
                    if chosen and desc["attempt"] == 1:
                        receipt.update(ok=False, infrastructure_error=True, reason="scheduler_attach_failed")
                f.mutate = fail_once
                f.drive()
                first_calls = list(f.calls)
                self.assertLess(len(first_calls), 55)
                expected = "validation_infrastructure_failed" if during_validation else "measurement_failed"
                self.assertEqual(f.state["state"], expected)
                f.restart()
                self.assertEqual(len(f.state["trials"]), 54)
                prior = f.state["prior_attempts"]
                self.assertEqual([(r["attempt"], r["infrastructure_error"]) for r in prior], [(1, True)])
                self.assertEqual(prior[0]["trial_id"], first_calls[-1][0])
                repeated = [attempt for name, attempt, _, _ in f.calls if name == prior[0]["trial_id"]]
                self.assertEqual(repeated, [1, 2])
                validate_snapshot(f.state, self.original, PROTOCOL)

    def test_changed_frozen_identity_or_archived_comparisons_do_not_pass_resume_audit(self):
        f = CampaignFixture(self.original)
        f.drive()
        for field in ("protocol", "source", "policy", "matrix", "freeze", "legacy", "interrupted"):
            with self.subTest(field=field):
                state = deepcopy(f.state)
                if field == "protocol":
                    state["reliability"]["protocol_sha256"] = "8c" * 32
                elif field == "source":
                    state["reliability"]["source_sha256"] = "8c" * 32
                elif field == "policy":
                    state["trials"][0]["policy"] = "B3"
                elif field == "matrix":
                    state["trials"].reverse()
                elif field == "freeze":
                    state["freeze"]["high"]["workload_cpus"] = [1]
                elif field == "legacy":
                    state["trials"][0] = deepcopy(self.original["trials"][0])
                else:
                    del state["trials"][0]["reliability_v2"]
                    state["trials"][0]["reason"] = "interrupted"
                with self.assertRaises(ValueError):
                    validate_snapshot(state, self.original, PROTOCOL)

    def test_validation_receipt_rechecks_placement_offline_execution_and_benchmark_grade(self):
        f = CampaignFixture(self.original)
        f.drive()
        for field in ("relay", "tape", "grade", "enrollment", "cleanup"):
            with self.subTest(field=field):
                state = deepcopy(f.state)
                row, = state["reliability"]["validation"]
                agent = next(a for a in row["agents"] if a["instance_id"] in PRIORITY)
                if field == "relay":
                    agent["relay"]["outbound_post_attempts"] = 1
                elif field == "tape":
                    agent["recording_sha256"] = "00" * 32
                elif field == "grade":
                    agent["grade_ok"] = False
                elif field == "enrollment":
                    row["observer"]["enrollment"]["ok"] = False
                else:
                    row["cleanup"][agent["instance_id"]] = False
                with self.assertRaises(ValueError):
                    validate_snapshot(state, self.original, PROTOCOL)


class ReliabilityDiagnosticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = json.loads(SOURCE.read_bytes())

    def setUp(self):
        self.state = reliability.new_diagnostic(self.original)
        self.saved = None
        self.sessions = []
        self.settings = []

    def save(self, state):
        self.saved = deepcopy(state)

    def dispatch(self, receipt):
        def run(intent, ids, setting):
            self.assertEqual(self.saved["active"], intent)
            self.assertEqual(ids, self.original["design"]["compositions"]["mixed"])
            self.assertTrue(PRIORITY <= set(ids))
            self.assertEqual(intent["policy"], "B1")
            self.assertEqual(setting, self.original["freeze"]["high"])
            self.sessions.append(intent["session_id"])
            self.settings.append(intent["attempt"])
            if isinstance(receipt, BaseException):
                raise receipt
            return receipt(intent["attempt"]) if callable(receipt) else receipt
        return run

    def run_diagnostic(self, receipt):
        reliability.execute_diagnostic(self.state, self.save, self.dispatch(receipt))

    def resume(self, receipt):
        self.state = deepcopy(self.saved)
        self.run_diagnostic(receipt)

    @staticmethod
    def native(verified=False, **extra):
        return {"ok": False, "diagnose_reliability": True, "matplotlib_exchange6_original_verified": verified,
                "agents": [{"fixture": "private-native-fixture"}], "raw": "private-native-fixture", **extra}

    def assert_screened(self):
        serialized = json.dumps(self.state)
        self.assertNotIn("private-native-fixture", serialized)
        self.assertNotIn('"agents":', serialized)
        self.assertNotIn("trials", self.state)
        self.assertNotIn("validation", self.state)

    def test_first_independent_proof_stops_despite_whole_replay_failure(self):
        self.run_diagnostic(self.native(True))
        self.assertEqual(self.sessions, ["v2-diagnose-mixed-high-a1"])
        self.assertEqual(self.state["state"], "original_verified")
        self.assertEqual(len(self.state["attempts"]), 1)
        self.assertIsNone(self.state["active"])
        self.assert_screened()
        self.resume(self.native(False))
        self.assertEqual(len(self.sessions), 1)

    def test_two_unsuccessful_starts_never_allocate_a_third_or_change_the_original(self):
        original = deepcopy(self.original)
        self.run_diagnostic(self.native(False))
        self.assertEqual(self.state["state"], "attempt_limit_reached")
        self.assertEqual(self.sessions, ["v2-diagnose-mixed-high-a1", "v2-diagnose-mixed-high-a2"])
        self.assertEqual(self.settings, [1, 2])
        self.assertEqual(len(self.state["attempts"]), 2)
        self.resume(self.native(True))
        self.assertEqual(len(self.sessions), 2)
        self.assertEqual(self.original, original)
        self.assert_screened()

    def test_interrupted_and_infrastructure_sessions_each_consume_one_start(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_diagnostic(KeyboardInterrupt())
        self.assertEqual(self.saved["active"]["attempt"], 1)
        self.resume(self.native(False, infrastructure_error=True, reason="scheduler_attach_failed"))
        self.resume(self.native(True))
        self.assertEqual(self.state["state"], "attempt_limit_reached")
        self.assertEqual(self.settings, [1, 2])
        self.assertEqual(len(self.state["attempts"]), 2)
        self.assert_screened()

    def test_unmarked_or_non_boolean_native_outcome_cannot_seal_the_original(self):
        for field in ("diagnose_reliability", "matplotlib_exchange6_original_verified"):
            for value in (None, "true", 1):
                with self.subTest(field=field, value=value):
                    self.state = reliability.new_diagnostic(self.original)
                    receipt = self.native(True)
                    if value is None:
                        del receipt[field]
                    else:
                        receipt[field] = value
                    with self.assertRaises(ValueError):
                        self.run_diagnostic(receipt)
                    self.assertNotEqual(self.state["state"], "original_verified")

    def test_restored_diagnostics_bind_the_placement_budget_and_screened_proof(self):
        self.run_diagnostic(self.native(False))
        terminal = deepcopy(self.state)
        for defect in ("roster", "load", "flag", "extra", "count", "terminal", "active"):
            with self.subTest(defect=defect):
                state = deepcopy(terminal)
                if defect == "roster":
                    state["assigned_ids"].reverse()
                elif defect == "load":
                    state["setting"]["workers"] = 0
                elif defect == "flag":
                    state["attempts"][0]["matplotlib_exchange6_original_verified"] = "true"
                elif defect == "extra":
                    state["attempts"][0]["agents"] = ["private-native-fixture"]
                elif defect == "count":
                    state["attempts"].append(deepcopy(state["attempts"][-1]))
                elif defect == "terminal":
                    state["state"] = "original_verified"
                else:
                    state["active"] = deepcopy(state["attempts"][-1])
                with self.assertRaises(ValueError):
                    reliability.execute_diagnostic(state, self.save, self.dispatch(self.native(True)))
                self.assertEqual(len(self.sessions), 2)
