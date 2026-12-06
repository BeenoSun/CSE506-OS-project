import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_native_catalog as catalog


class NativeCatalogTests(unittest.TestCase):
    def test_only_the_hash_matched_release_instructions_are_selected(self):
        prompt = catalog.PROMPT_START + b" local fixture"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            executable = directory / "client"
            executable.write_bytes(catalog.PROMPT_START + b" wrong candidate\x00" + prompt)
            with (patch.object(catalog, "PROMPT_SIZE", len(prompt)),
                  patch.object(catalog, "PROMPT_SHA256", hashlib.sha256(prompt).hexdigest())):
                self.assertEqual(catalog.released_fallback_prompt(executable), prompt.decode())
                with self.assertRaisesRegex(ValueError, "catalog digest"):
                    catalog.prepare_catalog(directory, executable)
                self.assertFalse((directory / "native-catalog.json").exists())

    def test_pinned_client_build_has_expected_native_catalog(self):
        executable = Path("/opt/cse506-offline/bin/codex")
        if not executable.is_file():
            self.skipTest("requires the pinned native benchmark executable")
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path, digest = catalog.prepare_catalog(directory, executable)
            with self.assertRaises(FileExistsError):
                catalog.prepare_catalog(directory, executable)
            data = path.read_bytes()
            self.assertEqual(digest, catalog.CATALOG_SHA256)
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            entry, = json.loads(data)["models"]
            self.assertEqual(entry["slug"], "gpt-6.2-sol")
            self.assertEqual(entry["apply_patch_tool_type"], "freeform")
            self.assertEqual(set(entry["model_messages"]), {"instructions_template"})
            self.assertEqual(hashlib.sha256(entry["model_messages"]["instructions_template"].encode()).hexdigest(),
                             catalog.PROMPT_SHA256)
            self.assertNotIn("guardian", entry)
            self.assertNotIn("tool_mode", entry)
            self.assertFalse(entry.get("use_responses_lite", False))

    def test_unrecognized_public_template_fails_before_creating_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            executable = directory / "client"
            executable.write_bytes(catalog.PROMPT_START + b" wrong template")
            with self.assertRaisesRegex(ValueError, "pinned Codex fallback"):
                catalog.prepare_catalog(directory, executable)
            self.assertFalse((directory / "native-catalog.json").exists())


if __name__ == "__main__":
    unittest.main()
