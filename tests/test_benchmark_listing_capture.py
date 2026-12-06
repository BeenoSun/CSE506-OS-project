import contextlib
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_listing_capture as capture


class ListingCaptureTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name)
        workspace_pin = patch.object(capture, "WORKSPACE", self.workspace)
        workspace_pin.start()
        self.addCleanup(workspace_pin.stop)
        (self.workspace / "one.py").touch()
        (self.workspace / "two.py").touch()
        self.command = ("sed -n '2,3p;5,8p' one.py; sed -n '1,2p' two.py; ls -al ..; "
                        "ls -al /opt/cse506-offline/bin; python3 -m pytest --version; "
                        "git rev-parse --is-shallow-repository")

    def validate(self, cmd):
        with patch.object(capture, "COMMAND_SHA256", sha256(cmd.encode()).hexdigest()):
            return capture.checked_command(self.workspace, cmd)

    def test_only_the_pinned_command_and_workspace_are_accepted(self):
        with self.assertRaises(ValueError):
            capture.checked_command(self.workspace, self.command)
        self.assertIn("sed -n '2,3p;5,8p' one.py", self.validate(self.command))
        with patch.object(capture, "COMMAND_SHA256", sha256(self.command.encode()).hexdigest()), self.assertRaises(ValueError):
            capture.checked_command(self.workspace.parent, self.command)

    def test_grammar_rejects_expansions_writes_and_additional_commands_even_if_digest_matches(self):
        for changed in (self.command + "; pwd", self.command.replace("ls -al ..", "ls -al $HOME"),
                        self.command.replace("two.py", "$(pwd)"), self.command.replace("one.py", "../two.py"),
                        self.command.replace("1,2p", "1,2w copy"), self.command.replace("ls -al ..", "ls -al .. > out"),
                        self.command.replace("--is-shallow-repository", "--show-toplevel"),
                        self.command.replace("pytest --version", "pytest --collect-only")):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.validate(changed)

    def test_source_read_rejects_symlink(self):
        path = self.workspace / "one.py"
        path.unlink()
        path.symlink_to(self.workspace / "two.py")
        with self.assertRaises(ValueError):
            self.validate(self.command)

    def fifth_command(self):
        return ("sed -n '1,2p' one.py; sed -n '3,4p' two.py; "
                "ls -a /usr/local/bin /usr/local/lib /tmp; "
                "grep -R -nE 'one=False|two=False' lib/matplotlib/tests | head -45; "
                "sed -n '5,6p' one.py; git status --short --ignored | head -35; ls -al /")

    def check_fifth(self, cmd):
        with patch.object(capture, "FIFTH_COMMAND_SHA256", sha256(cmd.encode()).hexdigest()):
            return capture.checked_command(self.workspace, cmd)

    def test_fifth_command_rebuilds_only_the_two_approved_pipelines(self):
        (self.workspace / "lib/matplotlib/tests").mkdir(parents=True)
        original = self.fifth_command()
        rebuilt = self.check_fifth(original)
        self.assertTrue(rebuilt.startswith('{ test "$(/usr/bin/stat -f -c %t /proc)" = 9fa0 || exit 1; '))
        self.assertIn("'one=False|two=False' lib/matplotlib/tests | head -45", rebuilt)
        self.assertIn("git status --short --ignored | head -35; ls -al /", rebuilt)
        with self.assertRaises(ValueError):
            capture.checked_command(self.workspace, original)
        for needle, replacement in (("grep -R", "grep -Rf"), ("/usr/local/lib", "/etc"),
                                    ("head -45", "sh"), ("one=False", ".*"),
                                    ("lib/matplotlib/tests", ".."), ("-al /", "-al /etc"),
                                    ("--short --ignored", "--short --porcelain"),
                                    ("two.py", "../two.py")):
            with self.subTest(needle=needle), self.assertRaises(ValueError):
                self.check_fifth(original.replace(needle, replacement))

    def test_fifth_command_rejects_recursive_search_crossing_symlink(self):
        tests = self.workspace / "lib/matplotlib/tests"
        tests.mkdir(parents=True)
        (tests / "outside").symlink_to(self.workspace.parent)
        with self.assertRaises(ValueError):
            self.check_fifth(self.fifth_command())

    @unittest.skipIf(os.getuid() == 0, "the capture workers must be unprivileged")
    def test_worker_runs_with_an_empty_home_and_read_only_network_isolated_sandbox(self):
        def check_sandbox(argv, **kwargs):
            self.assertEqual(argv[:3], [str(capture.CODEX), "--no-daemon", "sandbox"])
            fs = next(s for s in argv if s.startswith("permissions.fixture.filesystem"))
            self.assertIn(json.dumps(str(self.workspace)) + '="read"', fs)
            self.assertNotIn('"write"', fs)
            self.assertIn("permissions.fixture.network.enabled=false", argv)
            self.assertEqual(kwargs["cwd"], self.workspace)
            self.assertTrue(kwargs["close_fds"])
            self.assertEqual(set(Path(kwargs["env"]["CODEX_HOME"]).iterdir()), set())
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            kwargs["stdout"].write(b"fixture output")
            return capture.subprocess.CompletedProcess(argv, 0)

        with patch.object(capture, "COMMAND_SHA256", sha256(self.command.encode()).hexdigest()), \
                patch.object(capture.subprocess, "run", side_effect=check_sandbox):
            self.assertEqual(capture.capture_command(self.workspace, self.command), b"fixture output")

    def test_root_process_is_refused_before_execution(self):
        with patch.object(capture.os, "getuid", return_value=0), self.assertRaises(ValueError):
            capture.capture_command(self.workspace, self.command)

    def test_cli_emits_only_fixed_failure_for_a_non_fifo_destination(self):
        with tempfile.TemporaryFile(mode="w+") as dest, patch.object(sys, "stdout", dest), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(capture.main(), 1)
            dest.seek(0)
            self.assertEqual(dest.read(), "")
            self.assertEqual(error.getvalue(), "Private Matplotlib command capture failed.\n")

    def test_cli_releases_capture_to_a_root_parent_pipe_only(self):
        data = json.dumps({"workspace": str(self.workspace), "command": self.command}).encode()
        for parent_uid in (0, 1000):
            read_fd, write_fd = os.pipe()
            status = (f"Uid:\t{parent_uid}\t{parent_uid}\t{parent_uid}\t{parent_uid}\n").encode()
            with self.subTest(parent_uid=parent_uid), os.fdopen(read_fd, "rb") as reader:
                with os.fdopen(write_fd, "w") as writer, patch.object(sys, "stdout", writer), \
                        patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))), \
                        patch.object(Path, "read_bytes", return_value=status), \
                        patch.object(os, "getuid", return_value=1000), patch.object(os, "geteuid", return_value=1000), \
                        patch.object(capture, "capture_command", return_value=b"fixture") as execute, \
                        contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(capture.main(), int(parent_uid != 0))
                if parent_uid == 0:
                    execute.assert_called_once_with(self.workspace, self.command)
                    self.assertEqual(reader.read(), b"fixture")
                else:
                    execute.assert_not_called()
                    self.assertEqual(reader.read(), b"")
