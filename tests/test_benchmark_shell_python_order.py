from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_shell_python_order as ordering


COMMAND = "ls -a; command -v python; python -m pytest --version | grep version"
ROWS = [f"source line {n}\n" for n in range(371)]
ROWS[365] = ordering.ERROR_LINE
ROWS[0] = "x" * (10478 - len("".join(ROWS))) + ROWS[0]
ORIGINAL = "".join(ROWS)
DETAIL = {"original_error_positions": [365], "observed_error_positions": [363]}


def pin(command):
    return patch.object(ordering, "COMMAND_SHA256", sha256(command.encode()).hexdigest())


class PythonOrderTests(unittest.TestCase):
    def test_moves_exactly_one_diagnostic_and_preserves_entire_hidden_and_visible_body(self):
        with pin(COMMAND):
            [(current, detail)] = ordering.python_order_candidates(COMMAND, ORIGINAL)
            self.assertEqual(DETAIL, detail)
            expected = ROWS[:363] + [ordering.ERROR_LINE, *ROWS[363:365]] + ROWS[366:]
            self.assertEqual(current, "".join(expected))
            self.assertEqual(ordering.restore_python_order(COMMAND, ORIGINAL, detail), current)

    def test_program_probe_is_distinct_from_real_invocation_and_literal_stdout(self):
        for command in ("command -v python", "command -v python; echo 'python -m pytest --version'",
                        "command -v python; python3 -m pytest --version", "command -v python -m pytest --version",
                        COMMAND + "; python --version"):
            with self.subTest(command=command), pin(command):
                self.assertEqual(list(ordering.python_order_candidates(command, ORIGINAL)), [])
        self.assertEqual(list(ordering.python_order_candidates(COMMAND, ORIGINAL)), [])

    def test_different_shell_status_or_original_position_cannot_be_moved(self):
        for body in (ORIGINAL.replace("/bin/bash", "/bin/sh"), ORIGINAL.replace("line 1:", "line 2:"),
                     ORIGINAL.replace("python:", "python3:"), ORIGINAL.replace("command not found", "Permission denied"),
                     ORIGINAL + ordering.ERROR_LINE, "first\n" + ORIGINAL, ORIGINAL.removesuffix("\n")):
            with self.subTest(kind=body[0:1]), pin(COMMAND):
                self.assertEqual(list(ordering.python_order_candidates(COMMAND, body)), [])

    def test_only_historically_verified_positions_are_valid(self):
        with pin(COMMAND):
            for detail in ({**DETAIL, "observed_error_positions": [362]}, {**DETAIL, "original_error_positions": [366]},
                           {**DETAIL, "observed_error_positions": [363.0]}, {**DETAIL, "extra": 0}):
                with self.subTest(detail=detail), self.assertRaises(ValueError):
                    ordering.restore_python_order(COMMAND, ORIGINAL, detail)


if __name__ == "__main__":
    unittest.main()
