"""Verify the model-side projection against known native CLI file-change identities."""
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_patch_intent import patch_effects


def patch(*lines):
    return "\n".join(("*** Begin Patch", *lines, "*** End Patch")) + "\n"


def expected(pairs):
    encoded = json.dumps(sorted(pairs), ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return {"change_count": len(pairs), "changes_sha256": hashlib.sha256(encoded).hexdigest()}


class BenchmarkPatchIntentTests(unittest.TestCase):
    def test_direct_operations_match_sorted_native_jsonl_kind_and_relative_path(self):
        body = patch("*** Add File: src/café", "+private content", "*** Delete File: removed",
                     "*** Update File: old", "*** Move to: renamed", "@@", "-before", "+after")
        result = expected([["old", "update"], ["removed", "delete"], ["src/café", "add"]])
        self.assertEqual(patch_effects(body), result)
        self.assertEqual(patch_effects(body, shell=True), result)
        self.assertNotIn("private", str(result))

    def test_only_actual_hunk_headers_count(self):
        body = patch("*** Update File: one", "@@", "-*** Delete File: former",
                     "+*** Add File: after", "*** End of File", "*** Add File: added", "+*** Update File: text")
        self.assertEqual(patch_effects(body), expected([["added", "add"], ["one", "update"]]))

    def test_standalone_heredoc_resolves_cd_within_workspace(self):
        body = patch("*** Add File: ../output", "+abc", "*** Delete File: /work/task/lib/old")
        for head in ("cd lib && apply_patch <<PATCH", "cd '/work/task/lib' && applypatch <<'PATCH'",
                     'cd "/work/task/lib" && apply_patch << "PATCH"'):
            with self.subTest(head=head):
                self.assertEqual(patch_effects(head + "\n" + body + "PATCH\n", "/work/task", shell=True),
                                 expected([["output", "add"], ["lib/old", "delete"]]))

    def test_rejects_escape_in_source_destination_or_cd(self):
        for name in ("/work/other", "../outside", "src/../../outside"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                patch_effects(patch("*** Delete File: " + name), "/work/task")
            with self.subTest(move=name), self.assertRaises(ValueError):
                patch_effects(patch("*** Update File: x", "*** Move to: " + name, "@@", "-a", "+b"), "/work/task")
        with self.assertRaises(ValueError):
            patch_effects("cd .. && apply_patch <<'END'\n" + patch("*** Delete File: x") + "END",
                          "/work/task", shell=True)
        with self.assertRaises(ValueError):
            patch_effects(patch("*** Delete File: /no/workspace"))

    def test_compound_shell_is_never_attributed_to_native_file_change(self):
        heredoc = "apply_patch <<'END'\n" + patch("*** Delete File: x") + "END"
        for command in ("echo apply_patch", "true && " + heredoc, heredoc + "\nprintf done",
                        heredoc + "\nEND", "cd \"$HOME\" && " + heredoc):
            with self.subTest(command=command):
                self.assertIsNone(patch_effects(command, shell=True))

    def test_malformed_patch_fails_closed(self):
        for body in ("*** Begin Patch\n*** Add File: x", patch("*** Delete File: x", "extra"),
                     patch("*** Add File: file", "+x", "*** Delete File: ./file"),
                     patch("*** Add File: x", "*** Move to: destination"),
                     patch("*** Unknown File: x"), patch("*** Update File: x"), patch("*** Update File: x", "@@")):
            with self.subTest(body=body), self.assertRaises(ValueError):
                patch_effects(body)


if __name__ == "__main__":
    unittest.main()
