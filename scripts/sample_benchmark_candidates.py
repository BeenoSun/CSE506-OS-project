#!/usr/bin/env python3
"""Reproduce the prospective Follow-up 07 sample from public SWE-bench Lite metadata."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


DATASET = "SWE-bench/SWE-bench_Lite"
REVISION = "b0dde1093fe417d83b7184254edf8199c1f0dff5"
PARQUET = f"https://huggingface.co/datasets/{DATASET}/resolve/{REVISION}/data/test-00000-of-00001.parquet"
PARQUET_SHA256 = "438e281d80587aa7be470896ce410557002fde02d2ceee3e099331d308f62dd3"
ROWS = 300
SEED = "cse506-followup07-v1"
REPOS = ("astropy/astropy", "matplotlib/matplotlib", "pytest-dev/pytest",
         "scikit-learn/scikit-learn", "sphinx-doc/sphinx", "sympy/sympy")
COLUMNS = ("repo", "instance_id", "base_commit", "image", "version", "problem_statement")
EXCLUDE = re.compile(
    r"\b(?:cve[- ]\d{4}|vulnerab\w*|exploit(?:s|ed|ing|ation)?|securit(?:y|ies)|malicious|"
    r"denial[- ]of[- ]service|privilege escalation|attack(?:er|ers|ing|ed|s)?|remote code execution|"
    r"injection|authentication|authorization|credentials?)\b", re.IGNORECASE)


def sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_public_rows():
    """Fail closed if the dataset viewer serves a different commit or partial data."""
    rows = []
    for offset in range(0, ROWS, 100):
        query = urlencode(dict(dataset=DATASET, config="default", split="test", offset=offset,
                               length=100, revision=REVISION))
        with urlopen("https://datasets-server.huggingface.co/rows?" + query, timeout=45) as response:
            if response.headers.get("x-revision") != REVISION:
                raise ValueError("dataset viewer revision mismatch; use the pinned --parquet file")
            page = json.load(response)
        if page["num_rows_total"] != ROWS or page["partial"] or len(page["rows"]) != 100:
            raise ValueError("incomplete test split")
        for index, entry in enumerate(page["rows"], offset):
            if entry["row_idx"] != index or set(COLUMNS).intersection(entry["truncated_cells"]):
                raise ValueError("incomplete or out-of-order input row")
            rows.append({key: entry["row"][key] for key in COLUMNS})
    return rows


def read_parquet(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != PARQUET_SHA256:
        raise ValueError("SWE-bench Lite test parquet checksum mismatch")
    import pyarrow.parquet as parquet
    return parquet.read_table(path, columns=list(COLUMNS)).to_pylist()


def inventory(rows, count):
    if len(rows) != ROWS or len({row["instance_id"] for row in rows}) != ROWS:
        raise ValueError("expected the complete, unique SWE-bench Lite test split")
    if not 1 <= count <= 50:
        raise ValueError("count must be between 1 and 50")
    pools = {repo: [] for repo in REPOS}
    excluded = Counter()
    for index, row in enumerate(rows):
        repo = row["repo"]
        if repo not in pools:
            excluded["outside_repository_scope"] += 1
            continue
        if EXCLUDE.search(row["problem_statement"]):
            excluded["issue_text_exclusion"] += 1
            continue
        if not re.fullmatch(r"[a-f0-9]{40}", row["base_commit"]):
            raise ValueError("invalid benchmark base commit")
        candidate = {key: row[key] for key in COLUMNS if key != "problem_statement"}
        candidate["dataset_row_index"] = index
        candidate["problem_statement_sha256"] = sha256(row["problem_statement"])
        pools[repo].append(candidate)

    for pool in pools.values():
        pool.sort(key=lambda row: (sha256(SEED + "/" + row["instance_id"]), row["instance_id"]))
    ordered = [pool[rank] for rank in range(max(map(len, pools.values())))
               for pool in pools.values() if rank < len(pool)]
    if count > len(ordered):
        raise ValueError("insufficient eligible tasks")
    return {
        "dataset": DATASET, "config": "default", "split": "test", "revision": REVISION,
        "parquet_url": PARQUET, "parquet_sha256": PARQUET_SHA256, "split_rows": ROWS,
        "status": "prospective sample; no execution outcomes in this manifest",
        "seed": SEED, "repository_order": list(REPOS),
        "method": "Sort each repository by (SHA-256 of UTF-8 seed + '/' + instance_id, instance_id) "
                  "ascending. Take one per repository in the declared order per pass, skipping exhausted repositories.",
        "problem_statement_exclusion_regex_case_insensitive": EXCLUDE.pattern,
        "excluded_rows": {key: excluded[key] for key in ("outside_repository_scope", "issue_text_exclusion")},
        "eligible_by_repository": {repo: len(pool) for repo, pool in pools.items()},
        "candidates": [dict(position=pos, **row) for pos, row in enumerate(ordered[:count], 1)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=30, help="sample size, up to 50 (default 30)")
    parser.add_argument("--parquet", type=Path,
                        help="offline alternative: the pinned test parquet, with pyarrow installed")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = read_parquet(args.parquet) if args.parquet else read_public_rows()
    args.output.write_text(json.dumps(inventory(rows, args.count), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
