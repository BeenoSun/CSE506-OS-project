"""Offline control-flow tests for replaying admitted directory-listing differences."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_listing_revalidation as batch
from benchmark_listing_sidecar import supersedes_retry
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from restricted_hook import digest as evidence_digest
from run_benchmark_cohort import Paths, archive_retry, read, write


class ListingRevalidationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inventory = []
        self.paths = {}
        self.args = SimpleNamespace(phase="revalidate-listings", profile=NATIVE_PROFILE, protocol=STABLE_HOME_PROFILE,
                                    native_home_layout=STABLE_NATIVE_HOME_LAYOUT, record_only=False, retry=None,
                                    recapture=False, prepare_state=None, reserve_through=None)
        self.runner = SimpleNamespace(root=self.root, jobs=self.root / "tasks", profile=NATIVE_PROFILE,
                                      protocol=STABLE_HOME_PROFILE, args=self.args, prepare=lambda i: self.paths[i],
                                      publish=Mock())
        self.runner.jobs.mkdir()
        self.events = []
        self.allowed = set()
        self.archive = Mock(side_effect=self.archive_original)
        self.process = Mock(side_effect=self.run_replay)
        self.finish = Mock(return_value=0)
        self.preflight = self.enterContext(patch.object(batch, "eligible_retry", side_effect=self.admit))
        self.witness = self.enterContext(patch.object(batch, "retry_witness", side_effect=self.proof))
        self.supersedes = self.enterContext(patch.object(batch, "supersedes_retry", return_value=False))
        self.enterContext(patch("run_benchmark_cohort.os.chown"))

    def candidate(self, i, *, replay="failed", eligible=True):
        instance = f"fixture__repo-{i}"
        task = self.runner.jobs / instance
        work = task / "work"
        paths = Paths(instance, task, task / "state", work, work / "workspace")
        self.paths[instance] = paths
        (work / "record-grade").mkdir(parents=True)
        paths.tape.parent.mkdir()
        paths.tape.write_bytes(("private synthetic recording " + instance).encode())
        paths.tape.chmod(0o600)
        digest = hashlib.sha256(paths.tape.read_bytes()).hexdigest()
        method = dict(workflow_profile=NATIVE_PROFILE, native_home_layout=STABLE_NATIVE_HOME_LAYOUT)
        receipt = dict(method, instance_id=instance, ok=True, recording_sha256=digest)
        write(task / "record-verification.json", receipt)
        write(task / "record-client.json", dict(method, ok=True))
        write(work / "record-grade/result.json", dict(instance_id=instance, status="accepted"))
        status = dict(method, instance_id=instance, stage="done", phase="screening", independent_grade="accepted",
                      protocol_profile=STABLE_HOME_PROFILE, screening="accepted", replay=replay, attempt=3,
                      client_cpu=i * 2, relay_cpu=i * 2 + 1)
        if replay == "failed":
            status.update(replay_reason="replay_relay_failed", relay_diagnostics={
                "journal_status": "complete", "outbound_post_attempts": 0, "exchange_count": 1,
                "divergence_count": 1, "categories": {"reason": {"request_signature_mismatch": 1}}})
        write(task / "status.json", status)
        if replay in ("passed", "failed"):
            self.playback_evidence(paths, replay)
        if eligible:
            self.allowed.add(instance)
        self.inventory.append({"instance_id": instance, "base_commit": "a" * 40})
        return paths

    def playback_evidence(self, paths, replay, outbound=0):
        folder = paths.task / "replay-relay"
        folder.mkdir(exist_ok=True)
        rows = [{"type": "server_start", "mode": "replay", "source": "tape"},
                {"type": "exchange", "mode": "replay", "index": 0}]
        if replay == "failed":
            rows.append({"type": "divergence", "mode": "replay", "reason": "request_signature_mismatch",
                         "outbound_post_attempts": 0})
        rows.append({"type": "summary", "mode": "replay", "ok": replay == "passed", "requests": 1,
                     "expected": 1, "errors": int(replay == "failed"), "outbound_post_attempts": outbound})
        (folder / "journal.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        verification = paths.task / "replay-verification.json"
        if replay == "passed":
            receipt = read(paths.task / "record-verification.json")
            write(verification, dict(receipt, replay_outbound_requests=outbound))
        else:
            verification.unlink(missing_ok=True)

    def admit(self, paths):
        self.assertTrue((paths.task / "replay-relay/journal.jsonl").is_file())
        self.assertEqual(read(paths.task / "status.json")["replay"], "failed")
        self.events.append(("admit", paths.instance))
        return paths.instance in self.allowed

    def archive_original(self, paths, status):
        self.events.append(("archive", paths.instance))
        archive_retry(paths, status)

    def run_replay(self, runner, row, lane, options):
        self.assertIs(runner, self.runner)
        self.assertEqual(options.phase, "validate")
        self.assertIs(options.offline_retry, True)
        paths = self.paths[row["instance_id"]]
        status_file = paths.task / "status.json"
        status = read(status_file)
        self.assertEqual((status["stage"], status["screening"]), ("graded", "accepted"))
        self.assertEqual(lane, (status["client_cpu"], status["relay_cpu"]))
        self.events.append(("replay", paths.instance))
        status.update(stage="done", replay="passed")
        write(status_file, status)
        self.playback_evidence(paths, "passed")
        return True

    def revalidate(self, **options):
        return batch.revalidate(self.runner, self.inventory, self.args, read=read, write=write,
                                archive_retry=self.archive, process_candidate=self.process,
                                finish_validation=self.finish, **options)

    def mismatch(self, *args):
        self.run_replay(*args)
        paths = self.paths[args[1]["instance_id"]]
        status_file = paths.task / "status.json"
        write(status_file, dict(read(status_file), replay="failed", replay_reason="replay_relay_failed"))
        self.playback_evidence(paths, "failed")
        return True

    def failed_first_retry(self):
        paths = self.candidate(2)
        self.process.side_effect = self.mismatch
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual(read(paths.task / "status.json")["attempt"], 4)
        self.process.assert_called_once()
        self.process.side_effect = self.run_replay
        # Model the immutable receipt produced by the pre-witness workflow.
        marker = paths.task / "listing-revalidation-admission.json"
        legacy = read(marker)
        self.assertEqual(legacy.pop("witness"), self.proof(paths))
        write(marker, legacy)
        marker.chmod(0o400)
        return paths

    def proof(self, paths, index=4, capability="single_directory_exit_zero", policy="current"):
        stamp = hashlib.sha256(paths.tape.read_bytes()).hexdigest()
        def digest(field):
            return hashlib.sha256(f"synthetic {index} {field}".encode()).hexdigest()
        identity = dict(recording_sha256=stamp, failed_exchange=index, call_id_sha256=digest("call"),
                        original_result_sha256=digest("original"), observed_result_sha256=digest("observed"),
                        capability=capability, matcher_policy=policy)
        return dict(identity, evidence_sha256=evidence_digest(identity))

    def witnesses(self, paths):
        historical = self.proof(paths, policy="v1")
        current = self.proof(paths, 5, "multiple_listings")
        original_archive, = paths.task.glob("prior-*")

        def lookup(actual, *, archive=None, capabilities="current"):
            self.assertEqual(actual, paths)
            if archive is None:
                self.assertEqual(capabilities, "current")
                return current
            self.assertEqual((Path(archive), capabilities), (original_archive, "v1"))
            return historical

        self.witness.side_effect = lookup
        self.supersedes.side_effect = supersedes_retry
        return historical, current

    def test_positive_repeat_admission_preview_preserves_entire_private_task(self):
        paths = self.failed_first_retry()
        _, current = self.witnesses(paths)
        def snapshot():
            return {entry.relative_to(paths.task): (entry.stat().st_mode, entry.read_bytes() if entry.is_file() else None)
                    for entry in paths.task.rglob("*")}
        before = snapshot()
        status = read(paths.task / "status.json")
        planned = batch.plan_admission(paths, status, read)
        self.assertEqual((planned["schema"], planned["original_attempt"], planned["witness"]), (2, 4, current))
        self.assertEqual(snapshot(), before)
        self.assertFalse((paths.task / "listing-revalidation-witness-4.json").exists())
        self.assertEqual((self.archive.call_count, self.process.call_count), (1, 1))

    def test_later_witness_retries_once_with_preserved_tape_original_marker_and_failures(self):
        paths = self.failed_first_retry()
        marker = paths.task / "listing-revalidation-admission.json"
        first_admission = marker.read_bytes()
        original_tape = paths.tape.read_bytes()
        first_failures = {3: read(next(paths.task.glob("prior-*/status.json"))),
                          4: read(paths.task / "status.json")}
        earlier, later = self.witnesses(paths)
        self.assertEqual(self.revalidate(), 0)
        self.supersedes.assert_any_call(earlier, later)
        self.assertEqual(read(paths.task / "status.json")["attempt"], 5)
        self.assertEqual(read(paths.task / "status.json")["replay"], "passed")
        self.assertEqual(paths.tape.read_bytes(), original_tape)
        self.assertEqual(marker.read_bytes(), first_admission)
        archived = [read(p) for p in paths.task.glob("prior-*/status.json")]
        self.assertEqual({a["attempt"]: a for a in archived}, first_failures)
        new_marker = paths.task / "listing-revalidation-witness-4.json"
        self.assertEqual(read(new_marker)["original_attempt"], 4)
        self.assertEqual(read(new_marker)["recording_sha256"], hashlib.sha256(original_tape).hexdigest())
        new_admission = new_marker.read_bytes()
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual((self.archive.call_count, self.process.call_count), (2, 2))
        self.assertEqual(new_marker.read_bytes(), new_admission)

    def test_missing_historical_or_current_witness_and_nonsuperseding_evidence_leave_failure_intact(self):
        paths = self.failed_first_retry()
        original = (paths.task / "status.json").read_bytes()
        earlier, later = self.witnesses(paths)
        for archive_witness, current_witness, supersedes in [(None, later, True), (earlier, None, True),
                                                            (earlier, earlier, False), (earlier, later, False)]:
            with self.subTest(archive=bool(archive_witness), active=bool(current_witness), supersedes=supersedes):
                self.witness.side_effect = lambda _, *, archive=None, capabilities="current": (
                    archive_witness if archive is not None else current_witness)
                self.supersedes.side_effect = None
                self.supersedes.return_value = supersedes
                self.assertEqual(self.revalidate(), 0)
                self.assertEqual((paths.task / "status.json").read_bytes(), original)
                self.assertFalse((paths.task / "listing-revalidation-witness-4.json").exists())
                self.assertEqual((self.archive.call_count, self.process.call_count), (1, 1))

    def test_fresh_admission_requires_proof_matching_the_original_recording(self):
        paths = self.candidate(2)
        for witness in (None, dict(self.proof(paths), recording_sha256="e" * 64)):
            with self.subTest(missing=witness is None):
                self.witness.side_effect = None
                self.witness.return_value = witness
                try:
                    self.revalidate()
                except batch.ListingRevalidationError:
                    pass
                self.assertFalse((paths.task / "listing-revalidation-admission.json").exists())
                self.archive.assert_not_called()
                self.process.assert_not_called()

    def test_second_admission_survives_interruptions_before_archive_and_before_playback(self):
        paths = self.failed_first_retry()
        self.witnesses(paths)
        self.archive.side_effect = InterruptedError("before second archive")
        with self.assertRaises(InterruptedError):
            self.revalidate()
        marker = paths.task / "listing-revalidation-witness-4.json"
        admission = marker.read_bytes()
        self.assertEqual(read(paths.task / "status.json")["attempt"], 4)
        self.archive.side_effect = self.archive_original
        self.process.side_effect = InterruptedError("after second archive")
        with self.assertRaises(InterruptedError):
            self.revalidate()
        self.assertEqual(read(paths.task / "status.json")["stage"], "graded")
        self.assertEqual(len(list(paths.task.glob("prior-*/status.json"))), 2)
        self.process.side_effect = self.run_replay
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual(read(paths.task / "status.json")["attempt"], 5)
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual(marker.read_bytes(), admission)
        self.assertEqual(len(list(paths.task.glob("prior-*/status.json"))), 2)
        self.assertEqual(self.process.call_count, 3)

    def test_failed_second_replay_with_same_witness_does_not_open_a_third(self):
        paths = self.failed_first_retry()
        _, later = self.witnesses(paths)
        self.process.side_effect = self.mismatch
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual(read(paths.task / "status.json")["attempt"], 5)
        self.witness.side_effect = None
        self.witness.return_value = later
        self.supersedes.side_effect = None
        self.supersedes.return_value = False
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual((self.archive.call_count, self.process.call_count), (2, 2))
        self.assertFalse((paths.task / "listing-revalidation-witness-5.json").exists())

    def test_prior_replay_with_an_outbound_attempt_cannot_be_superseded(self):
        paths = self.failed_first_retry()
        self.playback_evidence(paths, "failed", outbound=1)
        self.witnesses(paths)
        self.witness.reset_mock()
        self.finish.reset_mock()
        self.assert_blocked()
        self.witness.assert_not_called()
        self.finish.assert_not_called()
        self.assertEqual((self.archive.call_count, self.process.call_count), (1, 1))

    def test_modified_previous_admission_stops_pending_second_replay(self):
        paths = self.failed_first_retry()
        self.witnesses(paths)
        self.process.side_effect = InterruptedError("between second archive and playback")
        with self.assertRaises(InterruptedError):
            self.revalidate()
        marker = paths.task / "listing-revalidation-admission.json"
        write(marker, dict(read(marker), witness=self.proof(paths)))
        self.process.side_effect = self.run_replay
        self.process.reset_mock()
        self.finish.reset_mock()
        self.assert_blocked()
        self.finish.assert_not_called()
        self.process.assert_not_called()

    def test_fixed_order_skips_ineligible_and_already_passed_and_is_repeatable(self):
        first = self.candidate(7)
        passed = self.candidate(3, replay="passed")
        other = self.candidate(8, eligible=False)
        second = self.candidate(1)
        originals = {p.instance: (p.tape.read_bytes(), read(p.task / "status.json")) for p in (first, passed, other, second)}
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual([value for event, value in self.events if event == "replay"], [first.instance, second.instance])
        for p in (first, second):
            self.assertLess(self.events.index(("admit", p.instance)), self.events.index(("archive", p.instance)))
            old, = p.task.glob("prior-*/status.json")
            self.assertEqual(read(old), originals[p.instance][1])
            self.assertEqual(p.tape.read_bytes(), originals[p.instance][0])
            self.assertEqual(read(p.task / "status.json")["attempt"], 4)
        for p in (passed, other):
            self.assertEqual(read(p.task / "status.json"), originals[p.instance][1])
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual(self.archive.call_count, 2)
        self.assertEqual(self.process.call_count, 2)
        self.assertTrue(self.finish.called)
        self.assertIs(self.finish.call_args.args[-1].offline_retry, True)
        self.assertNotIn(("admit", passed.instance), self.events)

    def test_replayed_mismatch_is_not_retried_forever_and_replacements_still_run(self):
        paths = self.candidate(2)
        def mismatch(*args):
            self.run_replay(*args)
            status = read(paths.task / "status.json")
            write(paths.task / "status.json", dict(status, replay="failed", replay_reason="replay_fidelity_failed"))
            self.playback_evidence(paths, "failed")
            return True
        self.process.side_effect = mismatch
        self.assertEqual(self.revalidate(), 0)
        attempts = self.preflight.call_count
        self.assertEqual(self.revalidate(), 0)
        self.assertEqual(self.preflight.call_count, attempts)
        self.process.assert_called_once()
        self.archive.assert_called_once()
        self.assertTrue(self.finish.called)

    def test_interruption_after_archive_resumes_without_new_admission_or_archiving_again(self):
        paths = self.candidate(2)
        self.process.side_effect = InterruptedError("synthetic interruption before playback")
        with self.assertRaises(InterruptedError):
            self.revalidate()
        self.assertEqual(read(paths.task / "status.json")["stage"], "graded")
        self.process.side_effect = self.run_replay
        self.assertEqual(self.revalidate(), 0)
        self.preflight.assert_called_once()
        self.archive.assert_called_once()
        self.assertEqual(len(list(paths.task.glob("prior-*"))), 1)

    def test_infrastructure_failure_stops_before_next_replay_and_final_selection(self):
        paths = self.candidate(2)
        self.candidate(4)
        def failed(*unused):
            status = read(paths.task / "status.json")
            write(paths.task / "status.json", dict(status, stage="replayed", reason="grader_unavailable"))
            return False
        self.process.side_effect = failed
        self.assertNotEqual(self.revalidate(), 0)
        self.process.assert_called_once()
        self.finish.assert_not_called()

    def test_batch_executor_receives_only_admitted_rows_and_offline_options(self):
        first = self.candidate(7)
        self.candidate(4, eligible=False)
        last = self.candidate(1)
        def wave(runner, rows, offline):
            self.assertEqual([row["instance_id"] for row in rows], [first.instance, last.instance])
            for row in rows:
                position = read(self.paths[row["instance_id"]].task / "status.json")
                self.run_replay(runner, row, (position["client_cpu"], position["relay_cpu"]), offline)
            return True
        validate = Mock(side_effect=wave)
        self.assertEqual(self.revalidate(validate_batch=validate), 0)
        validate.assert_called_once()
        self.process.assert_not_called()
        self.finish.assert_called_once()

    def test_inconsistent_fresh_outbound_count_blocks_final_validation(self):
        paths = self.candidate(1)
        def wrong_count(*args):
            self.run_replay(*args)
            self.playback_evidence(paths, "passed", outbound=1)
            return True
        self.process.side_effect = wrong_count
        self.assert_blocked()
        self.finish.assert_not_called()

    def test_changed_sealed_recording_fails_closed_before_resuming(self):
        paths = self.candidate(2)
        self.process.side_effect = InterruptedError("synthetic stop")
        with self.assertRaises(InterruptedError):
            self.revalidate()
        paths.tape.write_bytes(b"another synthetic recording")
        receipt = read(paths.task / "record-verification.json")
        write(paths.task / "record-verification.json",
              dict(receipt, recording_sha256=hashlib.sha256(paths.tape.read_bytes()).hexdigest()))
        self.assert_blocked()
        self.process.assert_called_once()

    def test_admission_is_bound_to_original_attempt_before_archive(self):
        paths = self.candidate(2)
        self.archive.side_effect = InterruptedError("synthetic stop after persisting admission")
        with self.assertRaises(InterruptedError):
            self.revalidate()
        marker = paths.task / "listing-revalidation-admission.json"
        admission = read(marker)
        self.assertEqual(admission["original_attempt"], 3)
        self.assertEqual(admission["recording_sha256"], hashlib.sha256(paths.tape.read_bytes()).hexdigest())
        before = marker.read_bytes()
        status = read(paths.task / "status.json")
        write(paths.task / "status.json", dict(status, attempt=9))
        self.archive.side_effect = self.archive_original
        self.assert_blocked()
        self.assertEqual(marker.read_bytes(), before)
        self.preflight.assert_called_once()
        self.archive.assert_called_once()
        self.process.assert_not_called()

    def assert_blocked(self):
        try:
            result = self.revalidate()
        except (ValueError, RuntimeError):
            return
        self.assertNotEqual(result, 0)

    def test_incomplete_inventory_or_other_profile_cannot_dispatch(self):
        self.candidate(1)
        fresh = self.candidate(2)
        current = read(fresh.task / "status.json")
        write(fresh.task / "status.json", dict(current, stage="new", screening="pending"))
        self.assert_blocked()
        self.process.assert_not_called()
        self.archive.assert_not_called()
        self.finish.assert_not_called()
        write(fresh.task / "status.json", current)
        self.runner.protocol = NATIVE_PROFILE
        self.assert_blocked()
        self.process.assert_not_called()
        self.finish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
