import copy
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_native_metrics as metrics


MS = 1_000_000
START = MS
END = 601 * MS
TOOL_KEY = "e" * 64
COMMAND = "a" * 64


def sample(cpu_ms):
    return {"root_pid": 219, "root_start_ticks": 9601, "cpu_ns": cpu_ms * MS,
            "quantum_ns": 10 * MS, "processes": 3}


def hook(event, at, cpu, request="a", **fields):
    gate = {"decision": "allow" if event == "PreToolUse" else "observe",
            "reason": "ok", "model_overlap": False, "phase_overlap": False,
            "tool_overlap": False, "violations": []}
    return {"event": event, "entry_ns": at * MS, "request_key": request * 64, "guard": gate,
            "synthetic": False, "valid_json": True, "error_present": False, "session_id": "session-1",
            "native_cpu": sample(cpu), "type": "codex_hook", **fields}


def model(start, stop, cpu_start, cpu_stop, request):
    return [hook("PreModelRequest", start, cpu_start, request),
            hook("PostModelRequest", stop, cpu_stop, request, status="completed")]


def tool_hook(event, at, cpu, key=TOOL_KEY):
    return hook(event, at, cpu, tool_name="Bash", tool_key=key, tool_use_id=key,
                command_sha256=COMMAND, tool_response_present=(event == "PostToolUse"))


def action(kind, key, start, stop, before, after):
    args = {"status": "completed"}
    if kind == "command_execution":
        args.update(command_sha256=COMMAND, output_sha256="b" * 64, exit_code=0)
    else:
        args.update(changes_sha256="c" * 64, change_count=1)
    return [
        {"event": "item.started", "ts_ns": start * MS, "item_id": key, "kind": kind,
         "native_cpu": sample(before)},
        {"event": "item.completed", "ts_ns": stop * MS, "item_id": key, "kind": kind,
         "native_cpu": sample(after), **args},
    ]


def patch_trace(with_opening=False):
    hooks = model(10, 100, 20, 60, "a")
    if with_opening:
        hooks.append(tool_hook("PreToolUse", 110, 60))
    hooks += model(240, 410, 90, 200, "b")
    hooks.append(hook("Stop", 550, 210))
    items = action("file_change", "item_1", 125, 195, 60, 90)
    return hooks, items


class NativePhaseMetricsTests(unittest.TestCase):
    def test_capacity_tracks_verified_evaluation_mask_only(self):
        hooks, items = patch_trace()
        # The measured local window is 140 ms with a 10 ms sampling tick.
        # 180 ms of service requires more than one core; 301 ms exceeds two.
        for row in hooks:
            row["affinity"] = [2, 4]
        items[1]["native_cpu"]["cpu_ns"] = 190 * MS
        for row, total in zip(hooks[2:], (240, 300, 310)):
            row["native_cpu"]["cpu_ns"] = total * MS
        checked = metrics.summarize_rows(hooks, items, START, END, evaluation_cpus=(2, 4))
        self.assertEqual(checked["tool_cpu_ns"], 180 * MS)
        with self.assertRaisesRegex(ValueError, "CPU capacity"):
            metrics.summarize_rows(hooks, items, START, END)
        hooks[0]["affinity"] = [2]
        with self.assertRaisesRegex(ValueError, "hook affinity"):
            metrics.summarize_rows(hooks, items, START, END, evaluation_cpus=(2, 4))
        hooks[0]["affinity"] = [2, 4]
        hooks[2]["native_cpu"]["cpu_ns"] = 361 * MS
        with self.assertRaisesRegex(ValueError, "CPU capacity"):
            metrics.summarize_rows(hooks, items, START, END, evaluation_cpus=(2, 4))

    def test_only_evaluation_reconciles_unstable_nonboundary_cli_sample(self):
        hooks, items = patch_trace(True)
        for row in hooks:
            row["affinity"] = [2]
        original = metrics.summarize_rows(hooks, items, START, END, evaluation_cpus=(2,))
        stamp = {"unavailable": "unstable_tree", "root_pid": 219, "root_start_ticks": 9601,
                 "sample_ns": items[0]["ts_ns"]}
        items[0]["native_cpu"] = stamp
        observed = metrics.summarize_rows(hooks, items, START, END, evaluation_cpus=(2,))
        self.assertEqual(observed["unavailable_cli_cpu_samples"], 1)
        self.assertEqual(observed["tool_cpu_ns"], original["tool_cpu_ns"])
        self.assertEqual(observed["tool_calls"], 1)
        with self.assertRaises(ValueError):
            metrics.summarize_rows(hooks, items, START, END)
        stamp["root_start_ticks"] += 1
        with self.assertRaises(ValueError):
            metrics.summarize_rows(hooks, items, START, END, evaluation_cpus=(2,))

    def test_unstable_cli_needed_to_partition_local_actions_fails(self):
        hooks, items = patch_trace(False)
        for row in hooks:
            row["affinity"] = [2]
        items += action("file_change", "item_2", 200, 210, 85, 90)
        items[2]["native_cpu"] = {"unavailable": "unstable_tree", "root_pid": 219,
                                   "root_start_ticks": 9601, "sample_ns": items[2]["ts_ns"]}
        with self.assertRaisesRegex(ValueError, "required action boundary"):
            metrics.summarize_rows(hooks, items, START, END, evaluation_cpus=(2,))

    def test_patch_with_and_without_shell_opening(self):
        for opened in (False, True):
            with self.subTest(intercepted_shell=opened):
                hooks, items = patch_trace(opened)
                result = metrics.summarize_rows(hooks, items, START, END)
                self.assertEqual(result["method"], "native_tree_phase_cpu_v1")
                self.assertEqual((result["shell_actions"], result["patch_actions"]), (0, 1))
                self.assertEqual((result["measured_actions"], result["tool_calls"]), (1, 1))
                self.assertEqual((result["tool_cpu_ns"], result["patch_cpu_ns"]), (30 * MS, 30 * MS))
                self.assertEqual(result["shell_cpu_ns"], 0)
                self.assertEqual((result["llm_to_tool"], result["tool_to_llm"]), (1, 1))
                self.assertEqual(result["wall_ns"], END - START)
                self.assertAlmostEqual(result["C"], 30 / 600)
                self.assertAlmostEqual(result["F"], 2 * 60 / 0.6)
                self.assertEqual(result["cpu_resolution_ns"], 10 * MS)

    def test_two_serial_actions_in_one_local_phase(self):
        hooks = model(10, 100, 20, 60, "a")
        hooks += [tool_hook("PreToolUse", 112, 60), tool_hook("PostToolUse", 180, 80)]
        hooks += model(300, 495, 120, 240, "b")
        hooks.append(hook("Stop", 550, 245))
        items = action("command_execution", "item_1", 120, 170, 60, 80)
        items += action("file_change", "item_2", 195, 280, 80, 120)
        result = metrics.summarize_rows(hooks, items, START, END)
        self.assertEqual((result["tool_calls"], result["measured_actions"]), (2, 2))
        self.assertEqual((result["llm_to_tool"], result["tool_to_llm"]), (1, 1))
        self.assertEqual((result["shell_actions"], result["patch_actions"]), (1, 1))
        self.assertEqual((result["shell_cpu_ns"], result["patch_cpu_ns"]), (20 * MS, 40 * MS))
        self.assertEqual(result["tool_cpu_ns"], 60 * MS)

    def test_subtracts_observer_cpu_and_rejects_missing_cli_sample(self):
        hooks, items = patch_trace(True)
        # Work before the opening snapshot has already been excluded. Only the
        # closing hook's newly included observer time should be subtracted.
        hooks[2]["native_cpu"]["observer_cpu_ns"] = 11 * MS
        hooks[3]["native_cpu"]["observer_cpu_ns"] = 5 * MS
        result = metrics.summarize_rows(hooks, items, START, END)
        self.assertEqual(result["hook_cpu_deducted_ns"], 5 * MS)
        self.assertEqual(result["tool_cpu_ns"], 25 * MS)
        items[1].pop("native_cpu")
        with self.assertRaises(ValueError):
            metrics.summarize_rows(hooks, items, START, END)

    def test_overlapping_tools_or_model_execution_is_rejected(self):
        hooks, items = patch_trace()
        second = action("file_change", "item_2", 150, 230, 65, 90)
        with self.assertRaises(ValueError):
            metrics.summarize_rows(hooks, [items[0], second[0], items[1], second[1]], START, END)
        items[1]["ts_ns"] = 285 * MS
        with self.assertRaises(ValueError):
            metrics.summarize_rows(hooks, items, START, END)

    def test_no_credit_for_unmatched_completion_or_denied_action(self):
        hooks, items = patch_trace(True)
        with self.assertRaises(ValueError):
            metrics.summarize_rows(hooks, items[1:], START, END)
        hooks[2]["guard"].update(decision="deny", reason="outside_profile")
        with self.assertRaises(ValueError):
            metrics.summarize_rows(hooks, items, START, END)

    def test_denial_without_execution_does_not_contaminate_later_model_gap(self):
        hooks = model(10, 90, 20, 40, "a")
        denied = tool_hook("PreToolUse", 110, 42)
        denied["guard"].update(decision="deny", reason="outside_profile")
        hooks.append(denied)
        hooks += model(145, 260, 50, 100, "b")
        hooks += model(455, 525, 150, 180, "c")
        hooks.append(hook("Stop", 550, 182))
        items = action("file_change", "item_2", 310, 420, 100, 150)
        result = metrics.summarize_rows(hooks, items, START, END)
        self.assertEqual((result["tool_calls"], result["patch_actions"]), (1, 1))
        self.assertEqual(result["tool_cpu_ns"], 50 * MS)
        self.assertEqual((result["llm_to_tool"], result["tool_to_llm"]), (1, 1))

    def test_changed_process_identity_and_large_counter_decrease(self):
        hooks, items = patch_trace()
        for field, invalid in (("root_start_ticks", 9602), ("root_pid", 220)):
            with self.subTest(field=field):
                changed = copy.deepcopy(hooks)
                changed[2]["native_cpu"][field] = invalid
                with self.assertRaises(ValueError):
                    metrics.summarize_rows(changed, items, START, END)
        for row in (hooks[2], items[1]):
            row["native_cpu"]["cpu_ns"] = 0
        with self.assertRaises(ValueError):
            metrics.summarize_rows(hooks, items, START, END)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux process accounting")
    def test_live_child_service_is_counted_once_when_reaped(self):
        worker = """import os, sys, time
read, write = os.pipe()
pid = os.fork()
if not pid:
    os.close(write)
    start = time.process_time_ns()
    while time.process_time_ns() - start < 120_000_000:
        pass
    print("spun", flush=True)
    os.read(read, 1)
    os._exit(0)
os.close(read)
sys.stdin.readline()
os.write(write, b"x")
os.waitpid(pid, 0)
print("reaped", flush=True)
sys.stdin.readline()
"""
        with subprocess.Popen([sys.executable, "-I", "-c", worker], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), "spun")
                live = metrics.sample_tree(child.pid)
                child.stdin.write("release\n")
                child.stdin.flush()
                self.assertEqual(child.stdout.readline().strip(), "reaped")
                reaped = metrics.sample_tree(child.pid)
            finally:
                child.stdin.close()
        self.assertEqual((live["processes"], reaped["processes"]), (2, 1))
        self.assertGreaterEqual(live["cpu_ns"], 120 * MS)
        self.assertLessEqual(abs(reaped["cpu_ns"] - live["cpu_ns"]), 2 * live["quantum_ns"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux process accounting")
    def test_sampler_counts_reaped_descendant_cpu_and_excludes_other_processes(self):
        # The observed process stays asleep on stdin except for a waited fork.
        # The CPU-burning grandchild exits before the second sample is taken.
        worker = """import os, sys, time
print("ready", flush=True)
for line in sys.stdin:
    if line.startswith("stop"):
        break
    child = os.fork()
    if not child:
        grandchild = os.fork()
        if not grandchild:
            start = time.process_time_ns()
            while time.process_time_ns() - start < 160_000_000:
                pass
            os._exit(0)
        os.waitpid(grandchild, 0)
        os._exit(0)
    os.waitpid(child, 0)
    print("done", flush=True)
"""
        outsider = """import time
start = time.process_time_ns()
while time.process_time_ns() - start < 120_000_000:
    pass
"""
        with subprocess.Popen([sys.executable, "-I", "-c", worker], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), "ready")
                before = metrics.sample_tree(child.pid)
                subprocess.run([sys.executable, "-I", "-c", outsider], check=True, timeout=10)
                idle = metrics.sample_tree(child.pid)
                child.stdin.write("run\n")
                child.stdin.flush()
                self.assertEqual(child.stdout.readline().strip(), "done")
                after = metrics.sample_tree(child.pid)
            finally:
                child.stdin.close()
            tolerance = 2 * after["quantum_ns"]
            self.assertEqual(before["root_start_ticks"], after["root_start_ticks"])
            self.assertLessEqual(idle["cpu_ns"] - before["cpu_ns"], tolerance)
            self.assertGreaterEqual(after["cpu_ns"] - idle["cpu_ns"], 160 * MS - tolerance)


if __name__ == "__main__":
    unittest.main()
