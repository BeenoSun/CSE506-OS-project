"""Exercise the replay acquisition batch without attaching a scheduler or calling a model."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_replay_trials as batch
import api_replay_fds
from replay_tape import make_exchange, request_signature, write_tape


class ReplayTrialTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "evidence"
        self.loader = self.root / "build/scx_agent"
        self.loader.parent.mkdir()
        self.loader.write_bytes(b"one scheduler build")
        self.codex = self.root / "codex"
        self.codex.touch()
        self.calls = []
        self.transport = []
        self.source_digest = "f" * 64

    def fixture_tape(self, path, workload):
        request = request_signature({"input": workload})
        data = [(1, b'data: {"type":"response.created","response":{}}\n\n'),
                (2, b'data: {"type":"response.completed","response":{}}\n\n')]
        write_tape(path, workload, [make_exchange(request, data)])

    def run_mock_batch(self, *, on_trial=None, imported=None, sched_state="disabled", **options):
        def trial(name, mode, workloads, output, account, codex, cpu, server_cpu, scratch, **transport):
            self.calls.append((name, mode, tuple(workloads), cpu, server_cpu))
            self.transport.append(transport)
            for workload in workloads:
                tape = self.output / "tapes" / (workload + ".json")
                if mode == "record":
                    tape.parent.mkdir(exist_ok=True)
                    self.fixture_tape(tape, workload)
                else:
                    self.assertTrue(tape.is_file())
            if on_trial:
                on_trial(name)
            return {}

        account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_name="agent", pw_dir=str(self.root))
        with patch.object(batch, "ROOT", self.root), \
             patch.object(batch.pwd, "getpwuid", return_value=account), \
             patch.object(batch, "state", return_value={"state": sched_state}), \
             patch.object(batch, "script_hashes", side_effect=lambda: {"fixture": self.source_digest}), \
             patch.object(batch, "run_trial", side_effect=trial):
            success = batch.run_batch(self.output, account.pw_uid, self.codex, 0, 10, tapes_from=imported, **options)
        report = json.loads((self.output / "batch.json").read_text())
        return success, report

    def test_record_each_fixture_once_then_replay_independent_pair(self):
        success, report = self.run_mock_batch()
        expected = [
            ("record-intervals", "record", ("intervals",)),
            ("replay-intervals-1", "replay", ("intervals",)),
            ("replay-intervals-2", "replay", ("intervals",)),
            ("record-ledger", "record", ("ledger",)),
            ("replay-pair-1", "replay", ("intervals", "ledger")),
            ("replay-pair-2", "replay", ("intervals", "ledger")),
        ]
        self.assertTrue(success, report)
        self.assertTrue(report["ok"])
        self.assertEqual([call[:3] for call in self.calls], expected)
        self.assertEqual([(r["name"], r["mode"], tuple(r["workloads"])) for r in report["runs"]], expected)
        self.assertTrue(all(row["ok"] for row in report["runs"]))
        self.assertTrue(all(call[3:] == (0, 10) for call in self.calls))

    def test_model_alias_reaches_all_six_trials_but_only_recordings_get_upstream(self):
        upstream = "http://127.0.0.1:9999/v1/responses"
        success, report = self.run_mock_batch(local_upstream=upstream, model="local-coder")
        self.assertTrue(success, report)
        self.assertEqual(report["model"], "local-coder")
        self.assertEqual(report["response_source"], "local_model")
        self.assertEqual(report["local_upstream_port"], 9999)
        self.assertEqual(len(self.transport), 6)
        for call, transport in zip(self.calls, self.transport):
            expected = {"model": "local-coder"}
            if call[1] == "record":
                expected["local_upstream"] = upstream
            self.assertEqual(transport, expected)

    def test_upstream_conflict_and_external_target_fail_before_creating_evidence(self):
        with self.assertRaisesRegex(ValueError, "offline"):
            self.run_mock_batch(imported=self.root, local_upstream="http://127.0.0.1:9999/v1/responses")
        with self.assertRaises(batch.UpstreamError):
            self.run_mock_batch(local_upstream="https://outside.invalid/v1/responses")
        self.assertFalse(self.output.exists())
        self.assertEqual(self.calls, [])

    def test_changed_local_model_process_cannot_record_the_second_fixture(self):
        original = {"pid": 123, "uid": os.getuid(), "start_ticks": 50, "cpu_affinity": [6],
                    "policy": 0, "loopback_port": 9999}
        with patch.object(batch, "local_model_identity", side_effect=[original, original,
                          {**original, "start_ticks": 60}]) as identity:
            success, report = self.run_mock_batch(local_upstream="http://127.0.0.1:9999/v1/responses",
                                                  model="local-coder", local_model_pid=123)
        self.assertFalse(success)
        self.assertEqual(report["error"], "local_model_lifetime_changed")
        self.assertEqual(report["local_model_process"], original)
        self.assertEqual(identity.call_count, 3)
        self.assertEqual([call[0] for call in self.calls], [
            "record-intervals", "replay-intervals-1", "replay-intervals-2"])

    def test_only_explicit_remote_recordings_use_authenticated_clients(self):
        account = SimpleNamespace(pw_uid=os.getuid() or 1000, pw_gid=os.getgid(), pw_name="agent",
                                  pw_dir=str(self.root))
        upstream = "http://127.0.0.1:9999/v1/responses"
        canary = b"fake-credential-for-this-test-only"
        relay_key_reads = []

        @contextmanager
        def fixture_fds():
            key_fd, writer = os.pipe()
            with os.fdopen(key_fd, "rb") as key, tempfile.TemporaryFile() as ledger:
                with os.fdopen(writer, "wb") as fixture:
                    fixture.write(canary)
                yield key.fileno(), ledger.fileno()

        def server(command, **kwargs):
            fds = kwargs.get("pass_fds", ())
            if fds:
                self.assertEqual(len(fds), 2)
                self.assertTrue(all(str(fd) in command for fd in fds))
                relay_key_reads.append(os.read(fds[0], 128))
                self.assertNotIn(canary.decode(), repr((command, kwargs["env"])))
            private = Path(command[command.index("--ready") + 1]).parent
            (private / "journal.jsonl").write_text("{}\n")
            if "record" == command[command.index("--mode") + 1]:
                (private / "tape.json").write_text("{}")
            return SimpleNamespace(returncode=0, poll=lambda: 0, wait=lambda timeout: 0)

        def client(command, **kwargs):
            self.assertFalse(kwargs.get("pass_fds"))
            self.assertNotIn(canary.decode(), repr((command, kwargs.get("env"))))
            directory = Path(command[command.index("--output") + 1])
            directory.mkdir()
            accepted = {"workload": "intervals", "acceptance_ok": True, "task_completed": True}
            (directory / "result.json").write_text(json.dumps({"ok": True, "state_after": "disabled",
                "task_count": 1, "background_count": 2, "tasks": [accepted]}))
            return SimpleNamespace(returncode=0)

        cases = [("local", "record", upstream, False), ("offline", "replay", upstream, False),
                 ("remote", "record", None, True), ("api", "record", None, False),
                 ("api-offline", "replay", None, False), ("extension", "record", None, False),
                 ("extension-offline", "replay", None, False)]
        for name, mode, source, authenticated in cases:
            with self.subTest(name=name):
                directory = self.root / name
                (directory / "tapes").mkdir(parents=True)
                scratch = directory / "scratch"
                scratch.mkdir()
                clarified = name.startswith("extension")
                public_api = name in {"api", "api-offline"} or clarified
                model = "gpt-5.4-mini" if public_api else "local-coder"
                bounded = authenticated or public_api
                with patch.object(api_replay_fds, "relay_fds", side_effect=fixture_fds) as acquire_key, \
                     patch.object(os, "chown"), \
                     patch.object(batch, "ready_info", return_value=("http://127.0.0.1:3000/test/v1", {})), \
                     patch.object(batch.subprocess, "Popen", side_effect=server) as launch_server, \
                     patch.object(batch.subprocess, "run", side_effect=client) as launch_client:
                    batch.run_trial(name, mode, ("intervals",), directory, account, self.codex, 0, 10,
                                    scratch, local_upstream=source, model=model,
                                    max_requests=8 if bounded else None, public_api=public_api,
                                    authorized_extension=name == "extension", clarified_intervals=clarified)
                server_cmd = launch_server.call_args.args[0]
                client_cmd = launch_client.call_args.args[0]
                self.assertEqual("--record-model" in client_cmd, authenticated)
                self.assertEqual("--public-api" in client_cmd, public_api)
                self.assertEqual(acquire_key.call_count, int(public_api and mode == "record"))
                self.assertEqual(bool(launch_server.call_args.kwargs.get("pass_fds")), public_api and mode == "record")
                self.assertEqual("--authorized-extension" in server_cmd, name == "extension")
                self.assertNotIn("--authorized-extension", client_cmd)
                self.assertEqual("--clarified-intervals" in client_cmd, clarified)
                if public_api:
                    self.assertEqual(set(launch_server.call_args.kwargs["env"]), {"HOME", "PATH", "LANG"})
                    self.assertEqual(set(launch_client.call_args.kwargs["env"]), {"PATH", "LANG"})
                    journal = directory / "streams" / name / "intervals.jsonl"
                    self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
                self.assertEqual("--max-requests" in client_cmd, bounded)
                self.assertEqual("--max-requests" in server_cmd, bounded)
                if bounded:
                    self.assertEqual(client_cmd[client_cmd.index("--max-requests") + 1], "8")
                    self.assertEqual(server_cmd[server_cmd.index("--max-requests") + 1], "8")
                self.assertEqual(client_cmd[client_cmd.index("--endpoint-model") + 1], model)
                self.assertNotIn(upstream, client_cmd)
                self.assertEqual("--local-upstream" in server_cmd, name == "local")
                if name == "local":
                    self.assertEqual(server_cmd[server_cmd.index("--local-upstream") + 1], upstream)
                else:
                    self.assertNotIn(upstream, server_cmd)
        self.assertEqual(relay_key_reads, [canary, canary])

    def test_replay_failure_stops_before_further_workloads(self):
        def fail(name):
            if name == "replay-intervals-1":
                raise batch.BatchFailure("fixture_request_diverged")

        success, report = self.run_mock_batch(on_trial=fail)
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "fixture_request_diverged")
        self.assertEqual([c[0] for c in self.calls], ["record-intervals", "replay-intervals-1"])
        self.assertFalse(report["runs"][-1]["ok"])

    def test_os_exception_cannot_leak_upstream_data_into_manifest(self):
        sensitive = "example-auth-header-private-for-test"

        def fail(name):
            raise OSError(sensitive)

        success, report = self.run_mock_batch(on_trial=fail)
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        self.assertNotIn(sensitive, json.dumps(report))
        self.assertEqual(len(self.calls), 1)

    def test_no_trials_when_other_scheduler_is_active(self):
        success, report = self.run_mock_batch(sched_state="enabled")
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        self.assertEqual(self.calls, [])

    def test_tape_is_immutable_after_record_even_if_next_replay_returns_success(self):
        def change_tape(name):
            if name == "replay-intervals-1":
                (self.output / "tapes/intervals.json").write_text('{"not":"the recorded stream"}')

        success, report = self.run_mock_batch(on_trial=change_tape)
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        self.assertEqual(len(self.calls), 2)

    def test_changed_acquisition_implementation_aborts_before_another_replay(self):
        def change_source(name):
            if name == "replay-intervals-1":
                self.source_digest = "a" * 64

        success, report = self.run_mock_batch(on_trial=change_source)
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        self.assertEqual([c[0] for c in self.calls], ["record-intervals", "replay-intervals-1"])

    def test_server_cpu_excludes_the_entire_workload_smt_core(self):
        with patch.object(Path, "read_text", return_value="0-1,8\n"):
            self.assertEqual(batch.server_cpu_for(0, None, {0, 1, 3, 8}), 3)
            self.assertEqual(batch.server_cpu_for(0, 3, {0, 1, 3, 8}), 3)
            for unavailable in (0, 1, 2, 8):
                with self.subTest(cpu=unavailable), self.assertRaises(ValueError):
                    batch.server_cpu_for(0, unavailable, {0, 1, 3, 8})
            with self.assertRaises(ValueError):
                batch.server_cpu_for(0, None, {0, 1, 8})

    def test_ready_info_binds_endpoint_to_real_process_and_keeps_capability_private(self):
        pid = os.getpid()
        start = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
        ready = {"pid": pid, "uid": os.getuid(), "start_ticks": start, "cpu_affinity": [11],
                 "base_url": "http://127.0.0.1:9876/" + "ab" * 16 + "/v1"}
        path = self.root / "ready.json"
        process = SimpleNamespace(pid=pid)
        account = SimpleNamespace(pw_uid=os.getuid())
        with patch.object(os, "sched_getaffinity", return_value={11}):
            path.write_text(json.dumps(ready))
            endpoint, identity = batch.ready_info(path, process, account, 11)
            self.assertEqual(endpoint, ready["base_url"])
            self.assertEqual(identity["start_ticks"], start)
            self.assertEqual(identity["port"], 9876)
            self.assertNotIn("ab" * 16, json.dumps(identity))
            path.write_text(json.dumps({**ready, "start_ticks": start + 1}))
            with self.assertRaisesRegex(batch.BatchFailure, "unexpected_endpoint_identity"):
                batch.ready_info(path, process, account, 11)

    def test_existing_output_cannot_be_reused_or_overwritten(self):
        self.output.mkdir()
        sentinel = self.output / "previous.json"
        sentinel.write_text("original fixture")
        with self.assertRaises(FileExistsError):
            self.run_mock_batch()
        self.assertEqual(sentinel.read_text(), "original fixture")
        self.assertFalse((self.output / "batch.json").exists())
        self.assertEqual(self.calls, [])

    def test_preexisting_tapes_run_offline_with_no_recording_or_source_mutation(self):
        source = self.root / "published"
        source.mkdir()
        for workload in ("intervals", "ledger"):
            self.fixture_tape(source / (workload + ".json"), workload)
        before = {f.name: f.read_bytes() for f in source.iterdir()}
        (source.parent / "batch.json").write_text(json.dumps({"model": "local-coder"}))
        success, report = self.run_mock_batch(imported=source)
        self.assertTrue(success, report)
        self.assertTrue(report["ok"])
        self.assertEqual([call[1] for call in self.calls], ["replay"] * 4)
        self.assertEqual(report["response_source"], "imported_tapes")
        self.assertEqual(report["model"], "local-coder")
        self.assertEqual(self.transport, [{"model": "local-coder"}] * 4)
        for name, content in before.items():
            copied = self.output / "tapes" / name
            self.assertEqual(copied.read_bytes(), content)
            self.assertFalse(copied.samefile(source / name))
            self.assertEqual((source / name).read_bytes(), content)

    def test_single_fixture_study_imports_only_its_tape_and_never_records(self):
        source = self.root / "tapes"
        source.mkdir()
        recorded = source / "intervals.json"
        self.fixture_tape(recorded, "intervals")
        (self.root / "batch.json").write_text(json.dumps({"model": "gpt-6.2-sol"}))
        success, report = self.run_mock_batch(imported=source, trials=batch.TRIALS[:2])
        self.assertTrue(success, report)
        self.assertEqual(self.calls, [("replay-intervals-1", "replay", ("intervals",), 0, 10)])
        self.assertEqual(self.transport, [{"model": "gpt-6.2-sol"}])
        self.assertEqual(report["tapes"], {"intervals": batch.sha256(recorded)})
        self.assertEqual(sorted(p.name for p in (self.output / "tapes").iterdir()), ["intervals.json"])


if __name__ == "__main__":
    unittest.main()
