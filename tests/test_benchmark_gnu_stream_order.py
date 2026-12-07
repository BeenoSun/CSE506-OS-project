import hashlib
import unittest

from benchmark_gnu_stream_order import (candidate_gnu_orders, compare_gnu_order, project_gnu_order,
                                        reconstruct_gnu_order, restore_gnu_order)


COMMAND = "sed -n 1,2p src/figure.py; ls /fixture/missing; grep -nE pattern file.py; find root -name name -print"
LS = "ls: cannot access '/fixture/missing': No such file or directory\n"
FIND = "find: ‘root’: No such file or directory\n"
GREP = "grep: file.py: No such file or directory\n"


class GnuStreamOrderTests(unittest.TestCase):
    def test_preserves_entire_stdout_and_stderr_sequences(self):
        old = "first\n" + LS + "second\n" + GREP + FIND + "third\n"
        new = "first\nsecond\nthird\n" + LS + GREP + FIND
        canon, obs = compare_gnu_order(COMMAND, old, new)
        self.assertEqual(canon, old)
        self.assertEqual(obs, {"original_error_positions": [1, 3, 4], "observed_error_positions": [3, 4, 5]})
        self.assertEqual(restore_gnu_order(COMMAND, canon, obs), new)
        self.assertEqual(reconstruct_gnu_order(COMMAND, old, hashlib.sha256(new.encode()).hexdigest()), new)
        self.assertEqual(reconstruct_gnu_order(COMMAND, new, hashlib.sha256(old.encode()).hexdigest()), old)

    def test_partial_projection_keeps_unrelated_fields_for_independent_proof(self):
        old = "clock 01:23\n" + LS + "stable\n"
        new = "clock 11:35\nstable\n" + LS
        self.assertIsNone(compare_gnu_order(COMMAND, old, new))
        canon, obs = project_gnu_order(COMMAND, old, new)
        self.assertEqual(canon, "clock 11:35\n" + LS + "stable\n")
        self.assertEqual(restore_gnu_order(COMMAND, canon, obs), new)

    def test_unrelated_or_unsafe_changes_stay_visible(self):
        old = LS + "first\nsecond\n"
        for incorrect in ("second\nfirst\n" + LS, "first\nsecond\n", "first\n" + LS,
                          "first\nsecond\n" + LS + "new\n", "first\nsecond\n" + LS.replace("No such file or directory", "Permission denied"),
                          "first\nsecond\n" + LS.replace("missing", "different")):
            self.assertIsNone(compare_gnu_order(COMMAND, old, incorrect))
        for false_command in ("printf '%s' 'ls /fixture/missing'", "rg '/fixture/missing'", "ls /other"):
            self.assertIsNone(compare_gnu_order(false_command, old, "first\nsecond\n" + LS))
        self.assertIsNone(compare_gnu_order(COMMAND, LS + GREP + "first\n", "first\n" + GREP + LS))
        self.assertIsNone(compare_gnu_order(COMMAND, old, old))
        self.assertIsNone(reconstruct_gnu_order(COMMAND, old, "0"*64))
        self.assertEqual(list(candidate_gnu_orders(COMMAND, old, limit=0)), [])

    def test_redirected_or_ambiguous_error_producers_are_ineligible(self):
        old, new = LS + "report\n", "report\n" + LS
        for shell in ("ls /fixture/missing 2>/dev/null; cat report",
                      "ls /fixture/missing 2>&1 | grep -v cannot; cat report",
                      "exec 2>/dev/null; ls /fixture/missing; cat report",
                      "{ printf hello; ls /fixture/missing; } 2>/dev/null; cat report",
                      "ls /fixture/missing; ls /fixture/missing 2>/dev/null; cat report",
                      "ls >/tmp/out /fixture/missing; cat report",
                      "false && ls /fixture/missing; cat report",
                      "true || ls /fixture/missing; cat report",
                      "if false; then false; ls /fixture/missing; fi; cat report"):
            with self.subTest(shell=shell):
                self.assertIsNone(compare_gnu_order(shell, old, new))
        self.assertIsNotNone(compare_gnu_order("ls /fixture/missing; ls /other 2>/dev/null", old, new))

    def test_forged_position_receipts_are_rejected(self):
        old, new = LS + "first\nsecond\n", "first\nsecond\n" + LS
        canon, detail = compare_gnu_order(COMMAND, old, new)
        for changed in ({"original_error_positions": [True]}, {"observed_error_positions": [-1]},
                        {"observed_error_positions": [True]}, {"observed_error_positions": [88]},
                        {"observed_error_positions": [0]}, {"unknown": "private"}):
            with self.assertRaises(ValueError):
                restore_gnu_order(COMMAND, canon, {**detail, **changed})


if __name__ == "__main__":
    unittest.main()
