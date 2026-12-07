import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_gnu_result as gnu
from benchmark_practical_match import practical_request
from benchmark_tool_result_evidence import SealedToolResult
from restricted_hook import digest
from test_benchmark_native_fidelity import exchange, shell_call


WORK = "/tmp/work/workspace"
COMMAND = "ls missing.proj; printf '%s\\n' ready"
OLD = "ls: cannot access 'missing.proj': No such file or directory\nready\n"
NEW = "ready\nls: cannot access 'missing.proj': No such file or directory\n"
HEADER = "Chunk ID: 85fbca\nWall time: 0.0030 seconds\nProcess exited with code 2\nOutput:\n"


def setup(case, *, cmd=COMMAND, original=OLD, received=NEW, header=HEADER):
    case.enterContext(patch.dict(gnu.SCOPE, {"fixture": ("f" * 64, {0: 1})}))
    call = shell_call("call_native", cmd)
    case.enterContext(patch.dict(gnu.CALL_PINS, {("fixture", 0): (digest(call["call_id"]), gnu._sha(cmd))}))
    def req(body):
        return {"input": [call, {"type": "function_call_output", "call_id": call["call_id"], "output": header+body}],
                "model": "gpt-6.2-sol", "stream": True}
    recorded, current = req(original), req(received)
    exchanges = [exchange([call], prior=[]), exchange([], prior=recorded["input"])]
    entry = SealedToolResult(0, {k:v for k,v in call.items() if k != "id"}, 1, exchanges[1]["request"]["sha256"],
                             digest(header+original), header+original)
    return current, recorded, exchanges, entry


class GNUResultTests(unittest.TestCase):
    def test_complete_candidate_and_independent_typed_reconstruction(self):
        current, recorded, sources, entry = setup(self)
        key = digest(entry.call["call_id"])
        def project(req, stamp="f"*64):
            return gnu.project_gnu_results(req, WORK, {key: entry}, sources, 1, "fixture", stamp)
        request, (detail,) = project(current)
        self.assertEqual(practical_request(request, WORK), practical_request(recorded, WORK))
        self.assertEqual(gnu.restore_gnu_item("fixture", "f"*64, entry, detail, WORK),
                         (HEADER+NEW, HEADER+OLD, NEW, OLD, OLD))
        for bad in (dict(detail,current_raw_sha256="a"*64),dict(detail,model_index=1),dict(detail,input_index=0)):
            with self.assertRaises(ValueError):
                gnu.restore_gnu_item("fixture", "f"*64, entry, bad, WORK)
        for value in (HEADER+NEW.replace("ready","different"), HEADER.replace("code 2","code 0")+NEW,
                      HEADER+NEW.replace("missing.proj", "other.proj")):
            changed = copy.deepcopy(current)
            changed["input"][-1]["output"] = value
            self.assertIsNone(project(changed))
        self.assertIsNone(project(current, "0"*64))
        unrelated = dict(current, instructions="new")
        intermediate, _ = project(unrelated)
        self.assertNotEqual(practical_request(intermediate,WORK), practical_request(recorded,WORK))

    def test_redirected_and_undeclared_diagnostics_or_changed_decisions(self):
        for cmd in ("ls missing.proj 2>/dev/null; cat report", "ls other.proj; cat report"):
            current, _, sources, entry = setup(self, cmd=cmd)
            key = digest(entry.call["call_id"])
            self.assertIsNone(gnu.project_gnu_results(current, WORK, {key:entry}, sources, 1,
                                                      "fixture", "f"*64))

    def test_missing_program_dispatch_binds_both_diagnostics_and_exit_to_frozen_call(self):
        header = HEADER.replace("code 2", "code 0")
        cmd = "git status; rg --files; rg -n sample; ls -a"
        error1 = "/bin/bash: line 2: rg: command not found\n"
        error2 = "/bin/bash: line 3: rg: command not found\n"
        old = "ready\n" + error1 + error2 + "setup.cfg\n"
        new = "ready\nsetup.cfg\n" + error1 + error2
        self.enterContext(patch.object(gnu, "MISSING_PROGRAM", {("fixture", 0)}))
        current, recorded, sources, entry = setup(self, cmd=cmd, original=old, received=new, header=header)
        key = digest(entry.call["call_id"])
        def project(req):
            return gnu.project_gnu_results(req, WORK, {key: entry}, sources, 1, "fixture", "f" * 64)
        adjusted, (detail,) = project(current)
        self.assertEqual(practical_request(adjusted, WORK), practical_request(recorded, WORK))
        self.assertEqual(gnu.restore_gnu_item("fixture", "f" * 64, entry, detail, WORK)[2:], (new, old, old))
        for bad in (header + new.replace("line 3", "line 4"), HEADER + new, header + new.replace("setup.cfg", "tox.ini")):
            req = copy.deepcopy(current)
            req["input"][-1]["output"] = bad
            self.assertIsNone(project(req))

    def test_clipped_python_requires_both_complete_native_and_signed_visible_output(self):
        from benchmark_directory_result_fidelity import render_clipped
        from benchmark_e2e_shell_witness import NativeShellResult
        from benchmark_shell_python_order import ERROR_LINE, OBSERVED_ROW, RECORDED_ROW
        cmd = "command -v python; python -m pytest --version"
        rows = [f"sample {i:03d}: " + "a" * 15 + "\n" for i in range(371)]
        rows[RECORDED_ROW] = ERROR_LINE
        rows[0] = "x" * (10478 - len("".join(rows))) + rows[0]
        old = "".join(rows)
        rows.insert(OBSERVED_ROW, rows.pop(RECORDED_ROW))
        new = "".join(rows)
        cmdsha = gnu._sha(cmd)
        self.enterContext(patch.object(gnu, "CLIPPED_PYTHON", ("fixture", 0)))
        self.enterContext(patch("benchmark_shell_python_order.COMMAND_SHA256", cmdsha))
        current, recorded, sources, entry = setup(self, cmd=cmd, original=render_clipped(old), received=render_clipped(new))
        origin = NativeShellResult(**vars(entry), full_output=old)
        key, stamp = digest(entry.call["call_id"]), "f" * 64
        def project(req, witnesses):
            return gnu.project_gnu_results(req, WORK, {key: entry}, sources, 1, "fixture", stamp, witnessed=witnesses)
        self.assertIsNone(project(current, {}))
        self.assertIsNone(project(current, {key: entry}))
        req, (detail,) = project(current, {key: origin})
        self.assertEqual(practical_request(req, WORK), practical_request(recorded, WORK))
        self.assertEqual(gnu.restore_gnu_item("fixture", stamp, origin, detail, WORK),
                         (HEADER + render_clipped(new), HEADER + render_clipped(old), new, old, old))
        for value in (HEADER + new, HEADER + render_clipped(new).replace("sample 366:", "sample 999:"),
                      HEADER.replace("code 2", "code 0") + render_clipped(new)):
            bad = copy.deepcopy(current)
            bad["input"][-1]["output"] = value
            self.assertIsNone(project(bad, {key: origin}))
        detail["current_raw_sha256"] = gnu._sha(render_clipped(new))
        with self.assertRaises(ValueError):
            gnu.restore_gnu_item("fixture", stamp, origin, detail, WORK)

    def test_historical_root_listing_source_composes_with_gnu_without_storing_other_output(self):
        from benchmark_listing_match import Witness, historical_request, root_listing_spans
        from benchmark_matplotlib_stream_listing import HEADER as root_header
        from test_benchmark_listing_match import ROOT_AFTER, ROOT_BEFORE, root_listing
        stamp = "f" * 64
        command = "ls missing.proj; ls -al /"
        call = shell_call("call_fixture", command)
        key, cmdsha = digest(call["call_id"]), gnu._sha(command)
        self.enterContext(patch.dict(gnu.SCOPE, {"root-fixture": (stamp, {4: 1})}))
        self.enterContext(patch.dict(gnu.CALL_PINS, {("root-fixture", 4): (key, cmdsha)}))
        self.enterContext(patch.object(gnu, "ROOT_LISTING", ("root-fixture", 4)))
        self.enterContext(patch("benchmark_matplotlib_stream_listing.FIFTH_COMMAND_SHA256", cmdsha))
        warning = OLD.splitlines(keepends=True)[0]
        first = warning + root_listing(ROOT_BEFORE,235)
        middle = warning + root_listing(ROOT_AFTER,247)
        actual = root_listing(ROOT_AFTER,247) + warning
        spans, proc = root_listing_spans(first, middle)
        witnesses = {call["call_id"]: Witness(4,first,tuple(spans),command,proc)}
        def result(body):
            return {"input": [call, {"type": "function_call_output", "call_id": call["call_id"],
                                     "output": root_header + body}], "model": "gpt-6.2-sol", "stream": True}
        sources = [exchange([],prior=[]) for _ in range(4)]
        sources += [exchange([call],prior=[]), exchange([],prior=result(first)["input"])]
        req, (detail,) = gnu.project_gnu_results(result(actual),WORK,{},sources,5,"root-fixture",stamp, historical=witnesses)
        self.assertEqual(req, result(middle))
        self.assertEqual(historical_request(req,WORK,witnesses,5)[:2], practical_request(result(first),WORK))
        origin = gnu.source_for("root-fixture",stamp,4,key,{},sources,WORK,historical=witnesses)
        decoded = gnu.restore_gnu_item("root-fixture",stamp,origin,detail,WORK,historical=witnesses)
        self.assertEqual(decoded[2:], (actual,middle,first))
        changed = copy.deepcopy(detail)
        changed["listing"]["observed_minutes"][0] = "00:01"
        with self.assertRaises(ValueError):
            gnu.restore_gnu_item("root-fixture",stamp,origin,changed,WORK,historical=witnesses)
