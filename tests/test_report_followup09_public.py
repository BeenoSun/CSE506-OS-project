import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import report_followup09_public as public


class PublicSchedulingReportTests(unittest.TestCase):
    def test_endpoints_require_distinct_contributing_repetitions(self):
        val = {"n": 125, "median": 123456789, "p95": 987654321}
        self.assertEqual(public.quantiles(val, 2, 1e6), {"n": 125, "repetitions": 2})
        self.assertEqual(public.quantiles(val, 3, 1e6), {"n": 125, "repetitions": 3,
                                                        "median": 123.46, "p95": 987.65})

    def test_incomplete_cell_suppresses_metrics_and_source_identifiers(self):
        cell = {"source": "F08 policy", "contention": "high", "composition": "mixed", "policy": "B1",
                "trials": 2, "trial_measurements": [{"session_id": "private-a"}, {"session_id": "private-b"}],
                "transitions": {"private-extra-field": 123456789012345}}
        with tempfile.TemporaryDirectory() as temp, patch.object(public, "local_inputs", return_value={"private-a": 1, "private-b": 2}):
            folder = Path(temp)
            (folder / "scheduling-analysis.json").write_text(json.dumps({"cells": [cell]}))
            aggregate = public.reduce(folder)
        item = aggregate["cells"][0]
        self.assertEqual(set(item), {"source", "contention", "composition", "policy", "trials", "repetitions"})
        self.assertNotIn("private", json.dumps(aggregate))
        self.assertIn("zero Follow-up 09 high-load policy trials", public.markdown(aggregate))

    def test_only_permitted_relative_references(self):
        report = Path("/tmp/project/docs/SCHEDULING_EFFECTIVENESS_RESULTS.md")
        for path in ("scheduling-aggregate.json", "evidence/followup09/scheduling-aggregate.json"):
            self.assertEqual(public.output_link(report, report.parent / path), path)
        with self.assertRaises(ValueError):
            public.output_link(report, Path("/tmp/private/scheduling-aggregate.json"))
        with self.assertRaises(ValueError):
            public.group(dict(source="private-session", contention="high", composition="mixed", policy="B1"))


if __name__ == "__main__":
    unittest.main()
