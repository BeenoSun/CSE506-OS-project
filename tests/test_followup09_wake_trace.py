import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from followup09.wake_trace import decode, export_wakes, phase_windows, program, WakeTrace


class PassiveWakeTests(unittest.TestCase):
    def setUp(self):
        self.owner = os.getuid()
        self.roster = [(1000 + i, 8000 + i, self.owner) for i in range(5)]
        self.agents = [{"instance_id": str(i), "pid": r[0], "started_ns": 100, "finished_ns": 700}
                       for i, r in enumerate(self.roster)]

    def hooks(self, i):
        pid, birth, owner = self.roster[i]
        leader = {"exe": "codex", "pid": pid, "uid": owner, "start_ticks": birth}
        rows = []
        for n, event in enumerate(("PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse", "PreModelRequest")):
            helper = {"pid": pid + 100 + n, "uid": owner, "start_ticks": 90 + n}
            entry = 110 + n * 100
            rows.append({"event": event, "entry_ns": entry, "write_ns": entry + 1, "pid": helper["pid"],
                         "ancestors": [helper, leader], "nearest_codex_ancestor": leader, "valid_json": True,
                         "guard": {"decision": "observe", "violations": [], "model_overlap": False,
                                   "phase_overlap": False, "tool_overlap": False},
                         "session_id": str(i), "request_key": "r", "tool_response_present": True, "tool_key": "t"})
        return rows

    def test_phase_windows_bind_tool_hook_lifetime_and_repeated_requests(self):
        windows, omitted = phase_windows(self.hooks(0), self.agents[0], self.roster[0])
        self.assertEqual([w[2] for w in windows], ["RESPONSE_READY", "REQUEST_READY"])
        self.assertEqual(windows[1][5], (1103, 93))
        self.assertEqual(omitted, 1)
        bad = self.hooks(0)
        bad[2]["nearest_codex_ancestor"] = {"pid": 999, "start_ticks": 8000, "uid": 1000, "exe": "codex"}
        with self.assertRaises(ValueError):
            phase_windows(bad, self.agents[0], self.roster[0])

    def test_join_every_qualifying_thread_wake_and_first_execution(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            hooks = {}
            for n in range(5):
                hooks[str(n)] = path / ("hook" + str(n))
                hooks[str(n)].write_text("".join(json.dumps(row)+"\n" for row in self.hooks(n)))
            rows = [["S", 1, 1], ["S", 2, 2]]
            for ns, tid, waker, waker_birth, stack_id, ran in [
                    (119, 44, 125, 22, 1, True), (179, 55, 125, 22, 1, True),
                    (240, 44, 125, 22, 1, True), (448, 44, 1103, 93, 2, True),
                    (456, 55, 1103, 94, 2, True), (468, 44, 1103, 93, 2, False)]:
                rows.append(["W", ns, 1000, 8000, tid, 1119, waker, waker_birth, stack_id])
                rows.append(["U", ns, tid, 1119, ns+2])
                if ran:
                    rows.append(["R", ns, tid, 1119, ns+8])
            (path/"wake-observer-status.json").write_text(json.dumps(
                dict(ok=True, wakes=6, wakeups=6, switches=5, members=self.roster)))
            (path/"wake-observer.jsonl").write_text("".join(json.dumps(row)+"\n" for row in rows))
            result = export_wakes(path, hooks, self.agents)
            self.assertTrue(result["ok"], result)
            self.assertEqual([row["latency_ns"] for row in result["events"]], [6, 6, 6, None])
            self.assertEqual(result["coverage"]["classified_without_switch"], 1)
            self.assertEqual(result["coverage"]["nonmatching_path_or_opener"], 1)
            self.assertEqual(result["coverage"]["outside_phase_windows"], 1)
            self.assertEqual(result["events"][2]["next_hook"], "PreModelRequest")

    def test_decoder_rejects_loss_unknown_identity_and_ring_count_disagreement(self):
        def parse(lines):
            src = [json.dumps({"type": "printf", "data": line}) for line in lines]
            out = io.StringIO()
            return decode(src, out, self.roster)
        valid = ["READY\n", "S 3   ep_poll_callback\n sock_def_readable\n tcp_data_ready\n",
                 "W 120 1000 8000 1077 100 1040 30 3", "U 120 1077 100 126",
                 "R 120 1077 100 150", "END 1 1 1 0"]
        self.assertEqual(parse(valid)["switches"], 1)
        with self.assertRaises(ValueError):
            parse([*valid[:-1], "END 5 1 1 0"])
        with self.assertRaises(ValueError):
            parse([*valid[:2], valid[2].replace(" 1000 ", " 1001 "), *valid[3:]])
        with self.assertRaisesRegex(ValueError, "lost"):
            decode([json.dumps({"type": "lost_events", "data": 77})], io.StringIO(), self.roster)

    def test_program_is_five_client_lifetime_scoped_and_includes_successful_wake(self):
        identities = [(1000+i, 110+i, 1000) for i in range(5)]
        script = program(identities, 100)
        for tgid, tick, _ in identities:
            self.assertIn(f"($g == {tgid} && $birth == {tick})", script)
        for tracepoint in ("sched_waking", "sched_wakeup", "sched_switch"):
            self.assertIn("rawtracepoint:"+tracepoint, script)
        with self.assertRaises(ValueError):
            program(identities[:4], 100)

    def test_diagnostic_text_and_blank_lines_do_not_mix_with_wake_records(self):
        identities = [(1000+i, 8000+i, 1000) for i in range(5)]
        service = min(os.sched_getaffinity(0))
        def launch(argv, **options):
            options["stdout"].write(b"stdin:5:12: WARNING: compiler diagnostic\n")
            options["stderr"].write(b"diagnostic on stderr\n")
            target = Path(argv[argv.index("-o") + 1])
            self.assertTrue(target.is_file())
            records = [json.dumps({"type": "printf", "data": v}) for v in
                       ("READY\n", "W 120 1000 8000 1077 100 1040 30 3", "U 120 1077 100 126",
                        "R 120 1077 100 150", "END 1 1 1 0")]
            target.write_text("\n" + "\n\n".join(records) + "\n")
            process = mock.Mock(returncode=0, pid=os.getpid())
            process.poll.return_value = None
            return process
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            observer = WakeTrace(directory, [r[0] for r in identities], service_cpu=service)
            with (mock.patch("followup09.wake_trace.os.geteuid", return_value=0),
                  mock.patch("followup09.wake_trace.os.sched_getaffinity", return_value={service}),
                  mock.patch("followup09.wake_trace.identity", side_effect=identities),
                  mock.patch("followup09.wake_trace.subprocess.Popen", side_effect=launch),
                  mock.patch.object(Path, "stat", wraps=Path.stat, autospec=True) as fake_stat):
                real_stat = os.stat
                fake_stat.side_effect = lambda path, *a, **kw: (SimpleNamespace(st_uid=0, st_mode=0o700)
                    if path == directory else real_stat(path, *a, **kw))
                with observer:
                    self.assertEqual(observer.report["reason"], "passive_collecting")
            self.assertTrue(observer.report["ok"], observer.report)
            self.assertEqual(observer.report["switches"], 1)
            self.assertIn("WARNING", (directory / "passive-bpftrace.stderr").read_text())
        for record in ('{"type":"printf","data":"W 1', '[]', 'WARNING: compiler diagnostic'):
            with self.subTest(record=record), self.assertRaises(ValueError):
                decode([record], io.StringIO(), self.roster)
