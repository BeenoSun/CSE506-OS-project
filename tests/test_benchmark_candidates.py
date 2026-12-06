import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sample_benchmark_candidates as sampler


class CandidateInventoryTests(unittest.TestCase):
    def rows(self):
        rows = []
        for index in range(sampler.ROWS):
            repo = sampler.REPOS[index % len(sampler.REPOS)]
            rows.append(dict(repo=repo, instance_id=f"{repo.replace('/', '__')}-{index}",
                             base_commit="a" * 40, image="image:latest", version="1",
                             problem_statement="Handle empty plot arrays", patch="grading-only"))
        return rows

    def test_stratified_prefix_exclusion_and_projection(self):
        rows = self.rows()
        rows[0]["problem_statement"] = "Security issue"
        rows[-1]["repo"] = "outside/repo"
        result = sampler.inventory(rows, 30)
        first = result["candidates"]
        self.assertEqual(first, sampler.inventory(rows, 50)["candidates"][:30])
        self.assertEqual(result["excluded_rows"], {"outside_repository_scope": 1, "issue_text_exclusion": 1})
        self.assertEqual([c["repo"] for c in first], list(sampler.REPOS) * 5)
        ids = [c["instance_id"] for c in first]
        self.assertEqual(len(set(ids)), 30)
        self.assertTrue(set(ids).isdisjoint((rows[0]["instance_id"], rows[-1]["instance_id"])))
        reordered = sampler.inventory(list(reversed(rows)), 30)
        self.assertEqual(ids, [c["instance_id"] for c in reordered["candidates"]])
        for candidate in first:
            self.assertNotIn("patch", candidate)
            self.assertNotIn("problem_statement", candidate)
            self.assertEqual(rows[candidate["dataset_row_index"]]["instance_id"], candidate["instance_id"])

    def test_insist_on_exact_dataset_input(self):
        with TemporaryDirectory() as name:
            path = Path(name) / "dataset.parquet"
            path.write_bytes(b"invalid")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                sampler.read_parquet(path)
        rows = self.rows()
        rows[1]["instance_id"] = rows[0]["instance_id"]
        with self.assertRaisesRegex(ValueError, "unique"):
            sampler.inventory(rows, 30)
        response = io.BytesIO(b"{}")
        response.headers = {"x-revision": "different"}
        with patch.object(sampler, "urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "revision mismatch"):
                sampler.read_public_rows()

    def test_refuse_truncated_issue_statement(self):
        entries = [dict(row=row, row_idx=i, truncated_cells=[]) for i, row in enumerate(self.rows()[:100])]
        entries[5]["truncated_cells"] = ["problem_statement"]
        response = io.BytesIO(json.dumps(dict(num_rows_total=300, rows=entries, partial=False)).encode())
        response.headers = {"x-revision": sampler.REVISION}
        with patch.object(sampler, "urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "input row"):
                sampler.read_public_rows()


if __name__ == "__main__":
    unittest.main()
