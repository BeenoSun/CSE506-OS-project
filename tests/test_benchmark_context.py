import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_context import canonical_environment, environment_components


def message(text, role="user"):
    return {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}


def grant(path, access):
    return f'<entry access="{access}"><path>{path}</path></entry>'


def environment(workspace="/run/work", *, date="2026-12-06", zone="Etc/UTC", entries="", extension=""):
    return (f"<environment_context><cwd>{workspace}</cwd><shell>bash</shell>"
            f"<current_date>{date}</current_date><timezone>{zone}</timezone>"
            f"<filesystem><workspace_roots><root>{workspace}</root></workspace_roots></filesystem>"
            f'<permission_profile type="managed"><file_system type="restricted">{entries}'
            f"</file_system></permission_profile>{extension}</environment_context>")


def canonical(text, workspace="/run/work"):
    return canonical_environment(message(text), workspace)


def contains_text(value, text):
    if isinstance(value, dict):
        return any(contains_text(v, text) for v in value.values())
    if isinstance(value, list):
        return any(contains_text(v, text) for v in value)
    return value == text


class BenchmarkContextTests(unittest.TestCase):
    def test_unknown_subtree_bytes_survive_while_known_components_remain_comparable(self):
        node = "<extension flag='x&gt;y'><entry/></extension>"
        source = environment(extension=node)
        changed = environment(extension=node.replace("<entry/>", "<entry />"))
        self.assertTrue(contains_text(canonical(source), node))
        self.assertNotEqual(canonical(source), canonical(changed))
        components = environment_components(canonical(source))
        self.assertEqual({k for k in components if components[k] != environment_components(canonical(changed))[k]},
                         {"other"})
        self.assertEqual(components["timezone"], environment_components(canonical(source.replace("Etc/UTC", "UTC")))["timezone"])

    def test_safely_parsed_fallback_exposes_only_fixed_component_digests(self):
        src = environment(extension="<unknown>before <child/> after</unknown>")
        fields = environment_components(canonical(src))
        self.assertEqual(set(fields), {"other", "shell", "cwd", "permissions", "workspace_roots", "date", "timezone"})
        for value in fields.values():
            self.assertRegex(value, r"^[0-9a-f]{64}$")
        raw = environment_components(canonical("<environment_context>broken"))
        self.assertEqual(set(raw), {"other"})
        self.assertRegex(raw["other"], r"^[0-9a-f]{64}$")

    def test_run_date_workspace_and_verified_timezone_alias(self):
        recorded = environment("/record/work", entries=grant("/record/work/src", "write"))
        replay = environment("/replay/work", date="2027-01-14", zone="UTC",
                             entries=grant("/replay/work/src", "write"))
        self.assertEqual(canonical(recorded, "/record/work"), canonical(replay, "/replay/work"))
        self.assertNotEqual(canonical(recorded, "/record/work"),
                            canonical(replay.replace(">UTC<", ">America/New_York<"), "/replay/work"))

    def test_absent_date_is_distinct_and_workspace_prefix_requires_a_component_boundary(self):
        before = environment("/record/work", entries=grant("/record/work-other", "read"))
        after = environment("/replay/work", entries=grant("/replay/work-other", "read"))
        self.assertNotEqual(canonical(before, "/record/work"), canonical(after, "/replay/work"))
        omitted = environment().replace("<current_date>2026-12-06</current_date>", "")
        self.assertNotEqual(canonical(omitted), canonical(environment()))

    def test_xml_attribute_order_and_interelement_formatting(self):
        source = environment(extension='<feature level="1" version="2">A</feature>')
        rendered = source.replace('level="1" version="2"', 'version="2" level="1"').replace("><", ">\n    <")
        self.assertEqual(canonical(source), canonical(rendered))

    def test_disjoint_absolute_grants_commute(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ("launcher", "meter")]
            for path in paths:
                path.touch()
            a, b = grant(paths[0], "read"), grant(paths[1], "write")
            self.assertEqual(canonical(environment(entries=a + b)), canonical(environment(entries=b + a)))

    def test_unverified_mixed_paths_keep_order_and_equal_rights_commute_across_aliases(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            actual, alias = root / "file", root / "alias"
            actual.touch()
            alias.symlink_to(actual)
            a, b = grant(actual, "read"), grant(alias, "read")
            self.assertEqual(canonical(environment(entries=a + b)), canonical(environment(entries=b + a)))
            for right in (grant(alias, "write"), grant(root / "absent", "write")):
                self.assertNotEqual(canonical(environment(entries=a + right)), canonical(environment(entries=right + a)))
            deny = grant(actual, "none")
            self.assertNotEqual(canonical(environment(entries=a + deny + b)), canonical(environment(entries=b + deny + a)))

    def test_overlapping_grants_and_access_modes_remain_distinguishable(self):
        outer, inner = grant("/run/work", "write"), grant("/run/work/.git", "read")
        self.assertNotEqual(canonical(environment(entries=outer + inner)), canonical(environment(entries=inner + outer)))
        self.assertNotEqual(canonical(environment(entries=outer)), canonical(environment(entries=grant("/run/work", "read"))))

    def test_special_grant_remains_a_barrier_between_absolute_grants(self):
        barrier = '<entry access="read"><special>:minimal</special></entry>'
        first, second = grant("/usr/bin/codex", "read"), grant("/tmp/meter", "write")
        self.assertNotEqual(canonical(environment(entries=first + barrier + second)),
                            canonical(environment(entries=second + barrier + first)))

    def test_only_recognized_client_locations_follow_the_restored_workspace(self):
        def body(root, suffix):
            workspace = root + "/workspace"
            return canonical(environment(workspace, entries=grant(root + "/active-client/" + suffix, "write")), workspace)
        for path in ("tool-usage", "home/.codex/skills"):
            with self.subTest(path=path):
                self.assertEqual(body("/record", path), body("/replay", path))
        for path in ("tool-usage-extra", "home/.codex", "other"):
            with self.subTest(path=path):
                self.assertNotEqual(body("/record", path), body("/replay", path))

    def test_unknown_values_and_nonvolatile_context_remain_distinguishable(self):
        before = environment(extension='<session scope="local">a</session>')
        for after in (before.replace(">a<", ">b<"), before.replace('"local"', '"remote"'),
                      before.replace("<session ", "<other ").replace("</session>", "</other>"),
                      before.replace(">bash<", ">zsh<")):
            with self.subTest(after=after):
                self.assertNotEqual(canonical(before), canonical(after))

    def test_mixed_or_unparseable_input_keeps_the_exact_received_text(self):
        mixed = environment(extension="<unknown>first <part/> second</unknown>")
        malformed = "<environment_context><cwd>/run/work</cwd></broken>"
        dtd = '<!DOCTYPE environment_context [<!ENTITY x "bash">]>' + environment().replace(">bash<", ">&x;<")
        processing = environment(extension="<?external fixture?>")
        for source in (mixed, malformed, dtd, processing):
            with self.subTest(source=source):
                self.assertTrue(contains_text(canonical(source), source))
                changed = source.replace("/run/work", "/different/path")
                self.assertNotEqual(canonical(source), canonical(changed, "/different/path"))

    def test_only_standalone_user_environment_messages_change(self):
        for item in (message("Please process this text. " + environment()), message(environment(), role="assistant"),
                     {"type": "function_call_output", "output": environment()}):
            with self.subTest(item=item):
                self.assertEqual(canonical_environment(item, "/run/work"), item)
        original = message(environment())
        untouched = copy.deepcopy(original)
        normalized = canonical_environment(original, "/run/work")
        self.assertEqual(original, untouched)
        self.assertNotEqual(normalized, original)
