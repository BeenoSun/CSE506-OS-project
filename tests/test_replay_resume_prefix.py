"""Test retention of an independently verified three-trial intervals prefix."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import resume_replay_trials as resume
from replay_tape import make_exchange, request_signature, write_tape


NAMES = ("record-intervals", "replay-intervals-1", "replay-intervals-2")


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(root):
    return {p.relative_to(root).as_posix(): digest(p) for p in root.rglob("*") if p.is_file()}


class PrefixTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.src, self.dst = self.root / "old", self.root / "fresh"
        self.src.mkdir()
        self.dst.mkdir()
        (self.dst / "tapes").mkdir()
        self.uid = os.getuid()
        self.model = "local-model"
        self.mpath = self.src / "batch.json"
        self.tape = self.src / "tapes/intervals.json"
        self.tape.parent.mkdir()
        frames = [(1, b'data: {"type":"response.created","response":{}}\n\n'),
                  (2, b'data: {"type":"response.completed","response":{}}\n\n')]
        write_tape(self.tape, "intervals", [make_exchange(request_signature({"input": "intervals"}), frames)])
        self.m = {"schema": 1, "ok": False, "uid": self.uid, "model": self.model,
                  "real_policy": "refined", "cpu": 0, "server_cpu": 10, "imported_tapes": False,
                  "response_source": "local_model", "loader_sha256": "a" * 64,
                  "acquisition_sha256": {"scripts/replay_server.py": "b" * 64},
                  "state_after": {"state":"disabled"}, "tapes":{"intervals":digest(self.tape)}, "runs":[]}
        self.trials = {}
        for i, name in enumerate(NAMES):
            mode = "record" if i == 0 else "replay"
            source = "local_responses" if i == 0 else "tape"
            endpoint = {"workload":"intervals", "uid":self.uid, "euid":self.uid, "pid": 40 + i,
                        "start_ticks": 20 + i, "port":32000 + i, "cpu_affinity":[10], "policy":0,
                        "returncode":0}
            row = {"name":name, "mode":mode, "workloads":["intervals"], "ok":True, "servers":[endpoint]}
            self.m["runs"].append(row)
            stage = self.src / name
            save(stage / "source-sha256.json", {"build/scx_agent":self.m["loader_sha256"], **self.m["acquisition_sha256"]})
            save(stage / "run.json", {"real_policy":"refined", "uid":self.uid, "cpu":0, "model":self.model,
                                      "workloads":["intervals"], "record_model":False})
            save(stage / "result.json", {"ok":True, "task_count":1, "tasks":[{"workload":"intervals",
                 "ok":True, "acceptance_ok":True, "task_completed":True}], "state_after":"disabled"})
            events = [{"type":"attached", "real_policy":"refined", "runtime_max_events":65536},
                      {"type":"stats", "stats":{"runtime_budget_exhausted":0}}]
            (stage / "scheduler.jsonl").write_text("".join(json.dumps(x) + "\n" for x in events))
            log = self.src / "streams" / name / "intervals.jsonl"
            log.parent.mkdir(parents=True)
            start = {"type":"server_start", "mode":mode, "source":source,
                     "pid":endpoint["pid"], "uid":self.uid, "start_ticks":endpoint["start_ticks"],
                     "scheduler_policy":0, "cpu_affinity":[10]}
            log.write_text(json.dumps(start) + '\n{"type":"summary","ok":true}\n')
            agent = {"endpoint_port":endpoint["port"],"stream":{"server_pid":endpoint["pid"],
                     "server_start_ticks":endpoint["start_ticks"], "server_uid":self.uid, "cpu_affinity":[10]},
                     "local":{"workload":"intervals"}}
            self.trials[name] = {"name":name, "mode":mode, "cpu":0, "model":self.model,
                                 "loader_sha256":self.m["loader_sha256"], "workloads":{"intervals":agent}}
        self.m["runs"].append({"name":"record-ledger","mode":"record","workloads":["ledger"],"ok":False})
        save(self.mpath, self.m)
        self.check_semantics = resume.verify_prefix_runs
        self.checked = self.enterContext(patch.object(resume, "verify_prefix_runs", side_effect=self.verify_stage))

    def verify_stage(self, staging, original, interval_digest):
        self.assertNotEqual(staging, self.src)
        self.assertEqual(interval_digest, digest(self.tape))
        self.assertEqual(original, self.m)
        for name in NAMES:
            self.assertEqual(inventory(staging / name), inventory(self.src / name))
            self.assertEqual(inventory(staging / "streams" / name), inventory(self.src / "streams" / name))

    def import_prefix(self, **kwargs):
        return resume.copy_interval_prefix(self.src, self.dst, self.uid, kwargs.get("model", self.model),
                                           kwargs.get("cpu", 0))

    def unpublished(self):
        self.assertFalse(any((self.dst / name).exists() for name in NAMES))
        self.assertFalse((self.dst / "tapes/intervals.json").exists())

    def test_copies_verified_prefix_and_proof_with_original_hashes(self):
        before = inventory(self.src)
        rows, origins = self.import_prefix()
        self.assertEqual([(r["name"], r.get("origin")) for r in rows],
                         [(name, "verified_prior_run") for name in NAMES])
        self.assertEqual(set(origins), set(NAMES))
        self.checked.assert_called_once()
        self.assertEqual(before, inventory(self.src))
        for name in NAMES:
            proof = origins[name]
            self.assertEqual(proof["manifest_sha256"], digest(self.mpath))
            self.assertEqual(proof["tape_sha256"], digest(self.tape))
            self.assertEqual(proof["loader_sha256"], self.m["loader_sha256"])
            self.assertEqual(proof["acquisition_sha256"], self.m["acquisition_sha256"])
            for path in (self.src / name).rglob("*"):
                if path.is_file():
                    entry = path.relative_to(self.src)
                    self.assertEqual(proof["stage_files_sha256"][entry.as_posix()], digest(path))
                    self.assertEqual(digest(self.dst / entry), digest(path))
                    self.assertFalse((self.dst / entry).samefile(path))
        self.assertEqual(digest(self.dst / "tapes/intervals.json"), digest(self.tape))
        self.assertFalse((self.dst / "record-ledger").exists())

    def test_checks_all_three_original_trials_and_compares_solo_work_to_the_recording(self):
        with patch.object(resume, "verify_run", side_effect=lambda root, name, *args, **kw: self.trials[name]) as verify, \
             patch.object(resume, "compare_local") as compare:
            self.check_semantics(self.src, self.m, digest(self.tape))
        self.assertEqual([c.args[1] for c in verify.call_args_list], list(NAMES))
        for call in verify.call_args_list:
            self.assertEqual(call.args[4], {"intervals": self.tape})
            self.assertFalse(call.kwargs["authenticated_record"])
        for call, name in zip(compare.call_args_list, NAMES[1:], strict=True):
            self.assertIs(call.args[0], self.trials[NAMES[0]]["workloads"]["intervals"]["local"])
            self.assertIs(call.args[1], self.trials[name]["workloads"]["intervals"]["local"])

    def test_origin_file_verification_rejects_post_copy_changes(self):
        rows, origins = self.import_prefix()
        save(self.dst / "batch.json", {**self.m, "prefix_origins": origins, "runs": rows})
        result = resume.verify_origin_files(self.dst)
        self.assertEqual(result["verified_prior_runs"], 3)
        self.assertEqual(result["original_manifest_sha256"], digest(self.mpath))
        artifact = self.dst / NAMES[-1] / "scheduler.jsonl"
        artifact.write_bytes(artifact.read_bytes() + b"\n")
        with self.assertRaisesRegex(resume.BatchFailure, "origin_file_changed"):
            resume.verify_origin_files(self.dst)

    def test_recording_tape_changed_before_reuse(self):
        self.tape.write_bytes(self.tape.read_bytes() + b"\n")
        with self.assertRaises(resume.BatchFailure):
            self.import_prefix()
        self.unpublished()

    def test_unaccepted_solo_replay_fails_whole_prefix(self):
        self.m["runs"][2]["ok"] = False
        save(self.mpath, self.m)
        with self.assertRaises(resume.BatchFailure):
            self.import_prefix()
        self.unpublished()

    def test_missing_recorded_run_fails_whole_prefix(self):
        self.m["runs"].pop(1)
        save(self.mpath, self.m)
        with self.assertRaises(resume.BatchFailure):
            self.import_prefix()
        self.unpublished()

    def test_repeated_accepted_solo_replay_is_ambiguous(self):
        self.m["runs"].append(copy.deepcopy(self.m["runs"][2]))
        save(self.mpath, self.m)
        with self.assertRaises(resume.BatchFailure):
            self.import_prefix()
        self.unpublished()

    def test_mismatched_model_and_cpu_fail_whole_prefix(self):
        for params in ({"model": "other"}, {"cpu": 9}):
            with self.subTest(params=params), self.assertRaises(resume.BatchFailure):
                self.import_prefix(**params)
            self.unpublished()

    def test_changed_acquisition_manifest_for_last_solo_replay_is_rejected(self):
        f = self.src / NAMES[-1] / "source-sha256.json"
        doc = json.loads(f.read_bytes())
        doc["scripts/replay_server.py"] = "f" * 64
        save(f, doc)
        with self.assertRaises(resume.BatchFailure):
            self.import_prefix()
        self.unpublished()

    def test_independent_verifier_rejection_publishes_no_partial_stage(self):
        self.checked.side_effect = resume.BatchFailure("mismatched fresh-workspace evidence")
        with self.assertRaises(resume.BatchFailure):
            self.import_prefix()
        self.unpublished()


if __name__ == "__main__":
    unittest.main()
