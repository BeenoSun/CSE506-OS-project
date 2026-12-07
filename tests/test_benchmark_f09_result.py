import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_f09_fields as fields
import benchmark_f09_result as result
from benchmark_directory_result_fidelity import render_clipped
from benchmark_e2e_gnu_result import _item
from benchmark_e2e_shell_witness import NativeShellResult
from benchmark_tool_result_evidence import SealedToolResult
from restricted_hook import digest
from test_benchmark_native_fidelity import exchange, shell_call


WORK = "/tmp/work/workspace"
HEADER = "Wall time: 0.01 seconds\nProcess exited with code 0\nOutput:\n"
D1 = "drwxr-xr-x 2 1000 1000 4096 Dec  6 15:43 .\n"
D2 = "drwx------ 3 1000 1000 4096 Dec  6 15:45 ..\n"
STAMP = "a" * 64


class Followup09Results(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(result.TAPES, fixture=STAMP))

    def setup_source(self, cmd, old, new, clipped=False):
        call = shell_call("call_test", cmd)
        def wire(raw):
            body = render_clipped(raw, None) if clipped else raw
            return {"input": [call, {"type": "function_call_output", "call_id": call["call_id"], "output": HEADER + body}]}
        old_req = wire(old)
        new_req = wire(new)
        tape = [exchange([call],prior=[]), exchange([],prior=old_req["input"])]
        value = old_req["input"][1]["output"]
        fields_ = (0, {k:v for k,v in call.items() if k != "id"}, 1, tape[1]["request"]["sha256"],
                   digest(value), value)
        key = digest(call["call_id"])
        entries = {key: NativeShellResult(*fields_, full_output=old) if clipped else SealedToolResult(*fields_)}
        def project(actual=new_req, stamp=STAMP, pool=entries):
            return result.project_results(actual, WORK, pool, tape, 1, "fixture", stamp)
        def restore(detail):
            return result.restore_result("fixture", STAMP, tape, 1, detail, WORK, entries)
        return project, restore, old_req, new_req

    def test_calendar_across_midnight_with_real_framed_call(self):
        old = "total 8\n" + D1 + D2 + "complete\n"
        new = old.replace("Dec  6 15:43", "Jan 10 05:12").replace("Dec  6 15:45", "Jan 10 05:13")
        project, restore, frozen, current = self.setup_source("ls -al", old, new)
        projected, (proof,) = project()
        self.assertEqual(projected, frozen)
        _, actual, recorded, raw, original = restore(proof)
        self.assertEqual((raw, original), (new, old))
        self.assertEqual(_item(current['input'][0], proof["item_shape"], actual, WORK),
                         _item(current['input'][0], proof["item_shape"], current["input"][1]["output"], WORK))
        for change in [("total 8","total 9"), ("1000", "1001"), ("complete", "different"),
                       ("code 0","code 1"), ("Jan 10 05:12","Feb 30 05:12")]:
            edited = copy.deepcopy(current)
            edited["input"][1]["output"] = edited["input"][1]["output"].replace(*change)
            self.assertIsNone(project(edited),change)
        self.assertIsNone(project(stamp="b"*64))
        self.assertIsNone(project(pool={}))
        altered = copy.deepcopy(proof)
        altered["changes"]["fields"][0][1] = "Jan 10 05:15"
        with self.assertRaises(ValueError):
            restore(altered)

    def test_clipped_directory_requires_matching_full_source(self):
        old = "original startup\n" + "b"*10500 + "\ntotal 8\n" + D1 + D2
        new = old.replace("Dec  6", "Mar 19")
        cmd = "some complex frozen listing"
        self.enterContext(patch.object(fields,"DIRECTORY_COMMANDS",{fields.sha(cmd)}))
        project, restore, prior, _ = self.setup_source(cmd, old, new, True)
        projected, (proof,) = project()
        self.assertEqual(projected,prior)
        self.assertEqual(restore(proof)[3:], (new,old))
        self.assertNotEqual(proof["current_raw_sha256"], fields.sha(render_clipped(new)))

    def test_only_last_pytest_summary_elapsed_field(self):
        old = "version 1.12\n=== 3 passed in 0.42s ===\n"
        actual = old.replace("0.42s","1.24s")
        self.enterContext(patch.object(fields, "DURATION", fields.sha("python3 run_tests.py")))
        project, restore, prior, _ = self.setup_source("python3 run_tests.py", old, actual)
        projected, (proof,) = project()
        self.assertEqual(projected,prior)
        self.assertEqual(restore(proof)[3:],(actual,old))
        self.assertIsNone(self.setup_source("echo pytest",old,actual)[0]())
        self.assertIsNone(self.setup_source("pytest -q",old,actual.replace("3 passed","2 passed"))[0]())
        self.assertIsNone(self.setup_source("pytest -q",old,actual.replace("1.12","1.13"))[0]())

    def test_missing_sidecar_uses_bounded_private_reverse_and_verifier_can_repeat_it(self):
        from followup09 import witness
        command = "ls missing.dat; pwd"
        error = "ls: cannot access 'missing.dat': No such file or directory\n"
        old, new = error + "ready\n", "ready\n" + error
        project, restore, prior, present = self.setup_source(command, old, new)
        with (patch.dict(witness.RECORDINGS, fixture=STAMP),
              patch.dict(witness.TARGETS, fixture=(0, fields.sha(command), fields.sha(old)))):
            projected, (detail,) = project(pool={})
            self.assertEqual(projected,prior)
            self.assertEqual(restore(detail)[3:],(new,old))
            modified = copy.deepcopy(detail)
            modified["changes"]["private_recovered_output"] += "unexpected output"
            with self.assertRaises(ValueError):
                restore(modified)
            denied = copy.deepcopy(present)
            denied["input"][1]["output"] += "Permission denied"
            self.assertIsNone(project(denied, pool={}))

    def test_split_gnu_diagnostic_bytes_preserves_both_streams(self):
        command = "ls missing.dat; pwd"
        error = "ls: cannot access 'missing.dat': No such file or directory\n"
        whole = "first line\n" + error + "second line\n"
        observed = "first line\nls: second line\ncannot access 'missing.dat': No such file or directory\n"
        self.enterContext(patch.object(fields, "SPLIT", fields.sha(command)))
        self.enterContext(patch.dict(result.CALL_PINS,{("fixture",0):(digest("call_test"),fields.sha(command))}))
        project, restore, prior, _ = self.setup_source(command,whole,observed)
        projected, (proof,) = project()
        self.assertEqual(projected,prior)
        self.assertEqual(restore(proof)[3:],(observed,whole))
        self.assertIsNone(self.setup_source(command,whole,observed.replace("first line","second line"))[0]())


if __name__ == "__main__":
    unittest.main()
