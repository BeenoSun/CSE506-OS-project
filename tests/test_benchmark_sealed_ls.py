"""Check exactly which fields in a real GNU directory listing can differ on replay."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_sealed_ls import compare_listing, listing_capability
from benchmark_listing_model import model_stdout


COMMAND = "pwd; ls -la; git status --short"
HEADER = "Process exited with code 0\nOutput:\n"
RUNTIME = "/opt/cse506-offline"


def call(command=COMMAND, **arguments):
    return {"type": "function_call", "name": "exec_command", "call_id": "test-shell",
            "arguments": json.dumps({"cmd": command, **arguments})}


def change_row(text, name, transform):
    lines = text.splitlines(keepends=True)
    indices = [i for i, row in enumerate(lines) if row.endswith(" " + name + "\n") and row[0] in "d-"]
    if len(indices) != 1:
        raise AssertionError("fixture did not contain exactly one matching listing row")
    n = indices[0]
    lines[n] = transform(lines[n])
    return "".join(lines)


def runtime_listing(role, minute):
    entries = {"/opt": [("d", "cse506-offline")], RUNTIME: [("d", "bin")],
               RUNTIME + "/bin": [("-", "codex")], ".agents": [], "..": [("d", "workspace")]}[role]
    lines = ["total 8\n"]
    for mode, name in [("d", "."), ("d", ".."), *entries]:
        display_time = minute if mode == "d" else "10:12"
        lines.append(f"{mode}rwxr-xr-x 2 root root 4096 Dec  4 {display_time} {name}\n")
    return "".join(lines)


class SealedListingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        work = Path(folder.name) / "work"
        self.root = work / "workspace"
        self.root.mkdir(parents=True)
        (self.root / "subdir").mkdir()
        (self.root / "file.txt").write_text("ordinary file\n")
        self.env = {"PATH": "/usr/bin:/bin", "HOME": folder.name, "LC_ALL": "C", "TZ": "UTC",
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_OPTIONAL_LOCKS": "0"}
        subprocess.run(["git", "init", "-q"], cwd=self.root, env=self.env, check=True)
        # A recent, fully past UTC date gets GNU ls's HH:MM form, including near midnight.
        when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=2)
        self.before = when.replace(hour=10, minute=12, second=0, microsecond=0).timestamp()
        self.after = when.replace(hour=11, minute=42, second=0, microsecond=0).timestamp()
        for child in self.root.iterdir():
            os.utime(child, (self.before, self.before))
        self.old = self.list_at(self.before)
        self.new = self.list_at(self.after)
        self.assertEqual(sum(a != b for a, b in zip(self.old.splitlines(), self.new.splitlines(), strict=True)), 2)

    def list_at(self, timestamp):
        for path in (self.root.parent, self.root):
            os.utime(path, (timestamp, timestamp))
        return HEADER + subprocess.check_output(["/bin/bash", "-c", COMMAND], cwd=self.root,
                                                 env=self.env).decode("ascii")

    def compare(self, model_call=None, original=None, actual=None, workspace=None):
        return compare_listing(model_call or call(), original or self.old, actual or self.new,
                               str(workspace or self.root))

    def test_matching_seals_bind_both_native_listing_bodies(self):
        for structured in (False, True):
            with self.subTest(structured=structured):
                original, actual = self.old, self.new
                if structured:
                    original = [{"type": "input_text", "text": original}]
                    actual = [{"type": "input_text", "text": actual}]
                match = self.compare(original=original, actual=actual)
                self.assertIsNotNone(match)
                self.assertEqual(match.projected_output, original)
                self.assertEqual(match.changed_fields, 2)
                self.assertEqual(match.original_stdout_sha256, hashlib.sha256(self.old[len(HEADER):].encode()).hexdigest())
                self.assertEqual(match.actual_stdout_sha256, hashlib.sha256(self.new[len(HEADER):].encode()).hexdigest())

        for name in (".", ".."):
            with self.subTest(single_changed_entry=name):
                actual = change_row(self.old, name, lambda row: row.replace("10:12", "11:42"))
                match = self.compare(actual=actual)
                self.assertIsNotNone(match)
                self.assertEqual(match.changed_fields, 1)
                self.assertEqual(match.projected_output, self.old)

    def test_regular_files_and_non_root_directories_keep_their_minutes(self):
        for name in ("file.txt", "subdir", ".git"):
            with self.subTest(entry=name):
                changed = change_row(self.new, name, lambda line: line.replace("10:12", "11:42"))
                self.assertIsNone(self.compare(actual=changed))
        for name in ("workspace", ".hidden", "..."):
            with self.subTest(lookalike=name):
                def rename(row):
                    return row.removesuffix(" .\n") + " " + name + "\n"
                self.assertIsNone(self.compare(original=change_row(self.old, ".", rename),
                                               actual=change_row(self.new, ".", rename)))

    def test_other_listing_fields_and_native_status_are_bound(self):
        mutations = {
            "permission": change_row(self.new, ".", lambda row: row.replace("drw", "d--", 1)),
            "link_count": change_row(self.new, ".", lambda row: row.replace(row.split()[1], "99", 1)),
            "invalid_minute": change_row(self.new, ".", lambda row: row.replace("11:42", "25:79")),
            "calendar_month": change_row(self.new, ".", lambda row: row.replace(
                row.split()[5], "Jan" if row.split()[5] != "Jan" else "Feb", 1)),
            "total": self.new.replace("total ", "total 9", 1),
            "workspace_path": self.new.replace(str(self.root), str(self.root) + "-other", 1),
            "versioned_text": self.new.replace("file.txt", "other.txt"),
            "suffix": self.new + "another result\n",
            "status": self.new.replace("code 0", "code 1", 1),
            "wrapper": self.new.replace("Output:\n", "Final output:\n", 1),
        }
        for label, actual in mutations.items():
            with self.subTest(field=label):
                self.assertNotEqual(self.new, actual)
                self.assertIsNone(self.compare(actual=actual))
        original = [{"type": "input_text", "text": self.old}]
        for actual in ([{"type": "output_text", "text": self.new}], [{"type": "input_text", "text": self.new},
                         {"type": "input_text", "text": "another fragment"}], self.new):
            with self.subTest(native_shape=type(actual).__name__):
                self.assertIsNone(self.compare(original=original, actual=actual))

    def test_only_the_issued_native_workspace_listing_can_authorize_substitution(self):
        for command in ("cat saved-listing.txt", "python -c 'print(1)'", "echo 'pwd; ls -la'",
                        "pwd; echo fabricated; ls -la", "pwd; ls -la /etc", "pwd; ls -la | cat",
                        "pwd; ls -la; x=$(date)", "pwd; ls -la; cat <<END\nanything\nEND",
                        "cd ..; pwd; ls -la"):
            with self.subTest(command=command):
                self.assertIsNone(self.compare(model_call=call(command)))
        for model_call in (call(workdir=str(self.root.parent)), dict(call(), name="apply_patch"),
                           dict(call(), namespace="different"), dict(call(), call_id=""),
                           dict(call(), type="custom_tool_call")):
            with self.subTest(shape=model_call["name"], args=model_call["arguments"]):
                self.assertIsNone(self.compare(model_call=model_call))
        other = self.root.parent / "different"
        self.assertIsNone(self.compare(workspace=other))

    def test_only_one_matching_disposable_runtime_inventory_is_admissible(self):
        for path, expected_role, count in (("/opt", "opt", 3), (RUNTIME, "runtime", 3),
                                           (RUNTIME + "/bin", "runtime_bin", 2)):
            issued = call("git status --short; ls -la " + path + "; git status --short")
            old, new = runtime_listing(path, "10:12"), runtime_listing(path, "11:42")
            with self.subTest(directory=path):
                match = self.compare(issued, HEADER + old, HEADER + new)
                self.assertIsNotNone(match)
                self.assertEqual(match.directory_role, expected_role)
                self.assertEqual(match.changed_fields, count)
                self.assertFalse(match.model_visible_only)
                self.assertIsNone(self.compare(issued, HEADER + old + old, HEADER + old + new))
                self.assertIsNone(self.compare(issued, HEADER + old + old, HEADER + new + old))
                for mode, name in (("drwxr-xr-x", "another-entry"), ("lrwxrwxrwx", "link -> other"),
                                   ("prw-------", "pipe")):
                    extra = f"{mode} 2 root root 4096 Dec  4 10:12 {name}\n"
                    self.assertIsNone(self.compare(issued, HEADER + old + extra, HEADER + new + extra))
        issued = call("ls -la " + RUNTIME + "/bin")
        old, new = runtime_listing(RUNTIME + "/bin", "10:12"), runtime_listing(RUNTIME + "/bin", "11:42")
        changed_binary = change_row(new, "codex", lambda row: row.replace("10:12", "11:42"))
        self.assertIsNone(self.compare(issued, HEADER + old, HEADER + changed_binary))

    def test_stable_failure_of_a_later_command_preserves_the_native_exit(self):
        issued = call("ls -la " + RUNTIME + "; false")
        old, new = [runtime_listing(RUNTIME, time) for time in ("10:12", "11:42")]
        for code in (1, 2):
            header = HEADER.replace("code 0", f"code {code}")
            self.assertEqual(listing_capability(issued, header + old, self.root), "matched_nonzero_exit")
            self.assertIsNotNone(self.compare(issued, header + old, header + new))
            self.assertIsNone(self.compare(issued, header + old, HEADER + new))

    def test_multi_operand_header_binds_the_eligible_group_and_capability(self):
        issued = call("git status --short; ls -la /opt /usr/bin")
        old, new = ["/opt:\n" + runtime_listing("/opt", time) + "\n/usr/bin:\ntotal 0\n"
                    for time in ("10:12", "11:42")]
        self.assertEqual(listing_capability(issued, HEADER + old, self.root), "multiple_listings")
        self.assertIsNotNone(self.compare(issued, HEADER + old, HEADER + new))
        wrong = old.replace("/opt:\n", "/etc:\n")
        self.assertIsNone(self.compare(issued, HEADER + wrong, HEADER + new.replace("/opt:\n", "/etc:\n")))

    def test_two_consecutive_runtime_inventories_have_distinct_command_order(self):
        path, path_bin = RUNTIME, RUNTIME + "/bin"
        issued = call(f"ls -la {path}; ls -la {path_bin}")
        old, new = [runtime_listing(path, hm) + runtime_listing(path_bin, hm) for hm in ("10:12", "11:42")]
        match = self.compare(issued, HEADER + old, HEADER + new)
        self.assertIsNotNone(match)
        self.assertEqual(match.changed_fields, 5)
        self.assertEqual(match.projected_output, HEADER + old)
        reversed_new = runtime_listing(path_bin, "11:42") + runtime_listing(path, "11:42")
        self.assertIsNone(self.compare(issued, HEADER + old, HEADER + reversed_new))
        self.assertIsNone(self.compare(call(f"ls -la {path_bin}; ls -la {path}"), HEADER + old, HEADER + new))
        self.assertIsNone(self.compare(issued, HEADER + old, HEADER + new + runtime_listing(path_bin, "11:42")))
        gap = "unattributed shell output\n"
        old_gap, new_gap = (runtime_listing(path, hm) + gap + runtime_listing(path_bin, hm)
                            for hm in ("10:12", "11:42"))
        self.assertIsNone(self.compare(issued, HEADER + old_gap, HEADER + new_gap))

    def test_generated_agents_and_parent_require_complete_disjoint_inventories(self):
        issued = call("sed -n 1p /dev/null; ls -la .agents; ls -la ..; ls /opt/cse506-offline/bin")
        old, new = [HEADER + runtime_listing(".agents", hm) + runtime_listing("..", hm) for hm in ("10:12", "11:42")]
        match = self.compare(issued, old, new)
        self.assertIsNotNone(match)
        self.assertEqual(match.changed_fields, 5)
        self.assertEqual(match.directory_role, "native_agents+workspace_parent")
        for altered in ("sed -n 1p /dev/null; ls -la .git; ls -la ..", "ls -la ../..; ls -la .agents"):
            self.assertIsNone(self.compare(call(altered), old, new))
        self.assertIsNone(self.compare(issued, old.replace(" workspace\n", " tracked\n"),
                                       new.replace(" workspace\n", " tracked\n")))

        misleading = runtime_listing(".agents", "09:12") + "drwxr-xr-x 2 root root 4096 Dec  4 10:12 skills\n"
        for stdout in (old, new):
            self.assertIsNone(listing_capability(issued, stdout + misleading, self.root))

    def test_only_a_transient_external_environment_prefix_precedes_the_listing(self):
        old, new = [HEADER + runtime_listing(RUNTIME, time) for time in ("10:12", "11:42")]
        target = "; ls -la " + RUNTIME + "; find ."
        issued = call("sed -n 1p /dev/null; PAGER=cat python3 -V" + target)
        self.assertIsNotNone(self.compare(issued, old, new))
        for prefix in ("PATH=/tmp", "PAGER=cat eval true", "PAGER=$(date) python3 -V"):
            self.assertIsNone(self.compare(call(prefix + target), old, new))

    def test_only_an_immutable_multi_operand_group_in_the_initial_visible_head_is_anchored(self):
        tail = "subsequent output\n" * 1100
        old, new = ["/opt:\n" + runtime_listing("/opt", time) + "\n/usr/bin:\n" for time in ("10:12", "11:42")]
        issued = call("ls -la /opt /usr/bin; cat extra")
        clipped = [HEADER + model_stdout(text + tail) for text in (old, new)]
        self.assertIsNotNone(self.compare(issued, *clipped))
        self.assertIsNone(self.compare(call("ls -la /opt /tmp; cat extra"), *clipped))
        tail_only = [HEADER + model_stdout(tail + text) for text in (old, new)]
        self.assertIsNone(self.compare(issued, *tail_only))

    def test_only_fully_visible_inventory_in_valid_native_clipping_is_accepted(self):
        tail = "tested content\n" * 1000
        old, new = (model_stdout(item.removeprefix(HEADER) + tail) for item in (self.old, self.new))
        self.assertIn(" chars truncated…", old)
        match = self.compare(call(), HEADER + old, HEADER + new)
        self.assertIsNotNone(match)
        self.assertEqual(match.changed_fields, 2)
        self.assertTrue(match.model_visible_only)
        self.assertEqual(match.projected_output, HEADER + old)
        for name, change in (("prefix", lambda s: s.replace("original token count", "original byte count")),
                             ("missing marker", lambda s: s.replace(" chars truncated…", " bytes truncated…")),
                             ("token total", lambda s: s.replace("token count: ", "token count: 1", 1)),
                             ("unequal halves", lambda s: s + "X"),
                             ("extra marker", lambda s: s + "…1 chars truncated…")):
            with self.subTest(clipping=name):
                self.assertIsNone(self.compare(call(), HEADER + change(old), HEADER + change(new)))


if __name__ == "__main__":
    unittest.main()
