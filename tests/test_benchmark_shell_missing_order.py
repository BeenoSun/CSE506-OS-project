import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_shell_missing_order import project_missing_order, restore_missing_order


COMMAND = "git status --short; rg --files --hidden | rg -n 'filename'; ls -a"
ONE = "/bin/bash: line 1: rg: command not found\n"
TWO = "/bin/bash: line 2: rg: command not found\n"
ORIGINAL = ONE + TWO + ".\n..\nfile\n"
CURRENT = ".\n" + ONE + "..\nfile\n" + TWO


class MissingProgramOrderTests(unittest.TestCase):
    def test_round_trip_reassembles_every_byte_without_sorting_inventory(self):
        projected, detail = project_missing_order(COMMAND, ORIGINAL, CURRENT)
        self.assertEqual(ORIGINAL, projected)
        self.assertEqual({"original_error_positions": [0, 1], "observed_error_positions": [1, 4]}, detail)
        self.assertEqual(restore_missing_order(COMMAND, ORIGINAL, detail), CURRENT)
        self.assertIsNone(project_missing_order(COMMAND, ORIGINAL, ORIGINAL))

    def test_preserves_program_shell_line_count_error_order_and_ordinary_stream(self):
        for bad in (CURRENT.replace("/bin/bash", "bash"), CURRENT.replace("/bin/bash", "/usr/bin/bash"),
                    CURRENT.replace("line 2:", "line 3:"), CURRENT.replace("rg:", "grep:"),
                    CURRENT.replace(TWO, ""), CURRENT + TWO, CURRENT.replace(ONE, TWO).replace(TWO, ONE),
                    ".\n" + TWO + "..\nfile\n" + ONE, CURRENT.replace("..\nfile\n", "file\n..\n"),
                    CURRENT.removesuffix("\n"), CURRENT.replace("file\n", "other\n"),
                    CURRENT.replace("command not found", "Permission denied")):
            with self.subTest(bad=bad):
                self.assertIsNone(project_missing_order(COMMAND, ORIGINAL, bad))

    def test_denials_and_noncommand_words_are_not_matched(self):
        for cmd in ("ls -a", "echo 'rg'; rg --files; rg -n word; ls -a", COMMAND.replace("rg --files", "cat rg")):
            self.assertIsNone(project_missing_order(cmd, ORIGINAL, CURRENT))
        denial = "/bin/bash: line 1: another: Permission denied\n"
        self.assertIsNone(project_missing_order(COMMAND, ORIGINAL + denial, CURRENT + denial))
        self.assertIsNone(project_missing_order(COMMAND, ORIGINAL.replace("/bin/", ""), CURRENT.replace("/bin/", "")))

    def test_forged_detail_cannot_move_stdout_or_accept_ambiguous_positions(self):
        _, detail = project_missing_order(COMMAND, ORIGINAL, CURRENT)
        for invalid in ({**detail, "observed_error_positions": [1, 1]}, {**detail, "extra": True},
                        {**detail, "original_error_positions": [False, True]},
                        {**detail, "observed_error_positions": [1, True]},
                        {**detail, "observed_error_positions": [0, 1]},
                        {**detail, "observed_error_positions": [1, 5]}):
            with self.subTest(detail=invalid), self.assertRaises(ValueError):
                restore_missing_order(COMMAND, ORIGINAL, invalid)


if __name__ == "__main__":
    unittest.main()
