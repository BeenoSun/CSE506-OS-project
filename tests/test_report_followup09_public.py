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

    def test_conditional_queue_bins_require_three_nonempty_repetitions_and_complete_histogram(self):
        q = {"counts": {"samples": 90, "both_nonempty": 9}, "depth": {}}
        for kind, n in (("all", 90), ("both", 9)):
            for lane in ("normal", "preferred"):
                q["depth"][f"{kind}_{lane}"] = {"n": n, "median_bin": 1, "p95_bin": 3, "overflow_bin": 64}
        counts = [{"samples": 30, "both_nonempty": n} for n in (4, 5, 0)]
        self.assertEqual(set(public.queue_quantiles(q, counts)), {"all_normal", "all_preferred"})
        counts = [{"samples": 30, "both_nonempty": n} for n in (4, 4, 1)]
        self.assertEqual(set(public.queue_quantiles(q, counts)), set(q["depth"]))
        q["depth"]["both_normal"]["n"] = 8
        self.assertNotIn("both_normal", public.queue_quantiles(q, counts))

    def test_grouped_exclusions_do_not_disclose_arbitrary_private_keys(self):
        counts = {"unverified_response_events": 2, "private-source-name": 4, "another-private-detail": 1}
        self.assertEqual(public.grouped_reasons(counts, public.TRANSITION_EXCLUSIONS),
                         {"unverified_response_events": 2, "other_extraction_errors": 5})

    def test_passive_summary_shows_measured_zero_missing_and_overwritten_separately(self):
        coverage = {"all_waking_events": 90, "all_without_switch": 5, "classified_without_switch": 1,
                    "classified_without_wakeup": 0, "overwritten_wakes": 4, "lost": 0}
        aggregate = public.selected_counts(coverage, public.WAKE_COUNTS)
        cell = {"source": "F09 diagnostic", "policy": "B1", "trials": 3,
                "observer_files": {"passive_wakes": {"exported": 3}},
                "wakes": {"passive_wakes": {"coverage": aggregate}}}
        lines = "\n".join(public.wake_coverage([cell]))
        self.assertIn("classified wakes numbered 0 and 1", lines)
        self.assertIn("missing switches totaled 5", lines)
        self.assertIn("4 pending wakes overwritten", lines)
        self.assertIn("transport losses totaled 0", lines)
        del aggregate["overwritten_wakes"]
        self.assertIn("observer supplied no overwrite count", "\n".join(public.wake_coverage([cell])))


if __name__ == "__main__":
    unittest.main()
