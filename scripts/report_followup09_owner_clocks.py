#!/usr/bin/env python3
"""Export unprivileged hook and native CLI timing proxies for the 81 Follow-up 08 trials."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import sys

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS / "followup09"))

from archive import CAMPAIGNS, TASKS, primitive_events, read_rows
from benchmark_native_actions import _cli_pairs

METRICS = ("post_hook_to_first_cli_ns", "cli_end_to_next_pre_hook_ns",
           "m2_upper_ns", "m3_lower_ns", "m3_upper_ns")


def actual_hooks(agent, hooks):
    return all(hook.get("nearest_codex_ancestor", {}).get("pid") == agent["pid"] and
               hook.get("uid") == os.getuid() and not hook.get("synthetic") and
               agent["started_ns"] <= hook["entry_ns"] <= agent["finished_ns"] for hook in hooks)


def completed_hook(posts, i):
    return (len(posts[i]) == 1 and posts[i][0]["status"] == "completed" and
            posts[i][0].get("error_present") is False)


def measure_agent(agent, trial):
    """Use each actual PreModelRequest interval to assign a consecutive group of CLI items."""
    root = TASKS / agent["instance_id"] / "work" / ("e2e-" + trial["session_id"] + "-client")
    hooks = read_rows(root / "hooks.jsonl", os.getuid())
    items = read_rows(root / "native-tools.jsonl", os.getuid())
    result = {k: agent[k] for k in ("instance_id", "pid", "started_ns", "finished_ns", "ok", "grade_ok", "replay_ok")}
    result.update(bounds=primitive_events([], hooks, items), events=[], exclusions=Counter(),
                  served=agent["relay"]["exchange_count"])
    lower, upper = agent["started_ns"], agent["finished_ns"]
    if not actual_hooks(agent, hooks):
        result["exclusions"]["hook_identity"] += 1
        return result
    pre = [h for h in hooks if h["event"] == "PreModelRequest"]
    starts = [h["entry_ns"] for h in pre]
    if starts != sorted(set(starts)):
        result["exclusions"]["invalid_pre_model_order"] += 1
        return result
    groups, posts = defaultdict(list), defaultdict(list)
    if items and items[-1]["event"] == "item.started":
        result["exclusions"]["trailing_uncompleted_item"] += 1
        items = items[:-1]
    try:
        pairs = _cli_pairs(items, lower, upper) if items else []
    except (ValueError, TypeError, KeyError, RuntimeError):
        result["exclusions"]["native_pairing_failed"] += 1
        return result
    for begin, end in pairs:
        groups[bisect_right(starts, begin["ts_ns"]) - 1].append((begin, end))
    for hook in hooks:
        if hook["event"] == "PostModelRequest":
            i = bisect_right(starts, hook["entry_ns"]) - 1
            if i >= 0 and pre[i]["request_key"] == hook["request_key"]:
                posts[i].append(hook)
    for i, tools in groups.items():
        if i < 0 or i >= result["served"] or not completed_hook(posts, i):
            result["exclusions"]["no_unique_successful_model_outcome"] += 1
            continue
        first = min(entry["ts_ns"] for entry, _ in tools)
        last = max(end["ts_ns"] for _, end in tools)
        post = posts[i][0]["entry_ns"]
        following = starts[i+1] if i+1 < len(starts) else None
        event = {"attempt_index": i, "native_actions": len(tools), "model_pre_entry_ns": starts[i],
                 "model_post_entry_ns": post, "first_cli_item_start_ns": first, "last_cli_item_end_ns": last,
                 "next_model_pre_entry_ns": following, "post_hook_to_first_cli_ns": first-post}
        if agent["ok"]:
            event["m2_upper_ns"] = first - starts[i]
        if following is not None and i+1 < result["served"]:
            event["cli_end_to_next_pre_hook_ns"] = following - last
            if agent["ok"] and completed_hook(posts, i+1):
                event["m3_lower_ns"] = following - last
                event["m3_upper_ns"] = posts[i+1][0]["entry_ns"] - last
        result["events"].append(event)
    return result


def export(output):
    if os.geteuid() == 0:
        raise ValueError("owner-clock export runs as the workload account")
    output.mkdir(parents=True, exist_ok=True)
    files, counts = [], Counter()
    cells = defaultdict(lambda: defaultdict(list))
    for campaign, digest in CAMPAIGNS.items():
        folder = "followup08-reliability" if campaign == "reliability-v2" else "followup08-heavy"
        raw = (ROOT / "docs/evidence" / folder / "snapshot.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("archived source snapshot changed")
        for trial in json.loads(raw)["trials"]:
            level = "moderate" if campaign == "reliability-v2" and trial["contention"] == "high" else trial["contention"]
            data = {k: trial[k] for k in ("trial_id", "session_id", "policy", "composition", "repetition", "ok")}
            data.update(contention=level, source_snapshot_sha256=digest, scope="unprivileged_cli_hook_proxies",
                        agents=[measure_agent(agent, trial) for agent in trial["agents"]])
            cell = cells[(level, trial["composition"], trial["policy"])]
            for a in data["agents"]:
                counts["all_agents"] += 1
                counts["hook_events"] += len(a["bounds"]["hooks"])
                counts["native_item_events"] += len(a["bounds"]["native"])
                counts["proxy_batches"] += len(a["events"])
                for event in a["events"]:
                    for field in METRICS:
                        if field in event:
                            counts[field] += 1
                            cell[field].append(event[field])
            compressed = gzip.compress((json.dumps(data, separators=(",", ":")) + "\n").encode(),
                                       compresslevel=4, mtime=0)
            name = trial["session_id"] + ".json.gz"
            (output/name).write_bytes(compressed)
            files.append({"file": name, "sha256": hashlib.sha256(compressed).hexdigest()})
    summary = []
    for (level, comp, policy), numbers in cells.items():
        row = {"contention": level, "composition": comp, "policy": policy}
        for field, values in numbers.items():
            ordered = sorted(values)
            row[field] = {"n": len(values), "median_ns": statistics.median(ordered),
                          "p95_ns": ordered[math.ceil(.95 * len(ordered)) - 1],
                          "negative": sum(v < 0 for v in values)}
        summary.append(row)
    manifest = {
        "scope": "owner-readable fallback: tool groups by observed PreModelRequest intervals; no model tool identity or server send/arrival clocks",
        "m2_proxy": "first CLI item.started minus successful PostModelRequest hook entry (not a verified bound on response.completed)",
        "m2_upper": "first CLI item.started minus PreModelRequest hook entry; only full successful agent replays",
        "m3_proxy": "next PreModelRequest hook entry minus last CLI item.completed",
        "m3_bounds": "next successful PreModelRequest/PostModelRequest hook interval minus last CLI completion, only full successful agent replays; bounds conditional on successful request bracketing",
        "counts": counts, "sources": CAMPAIGNS, "files": files, "cells": summary}
    (output/"manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="directory for the screened owner-clock artifacts")
    args = parser.parse_args()
    print(json.dumps(export(args.output)["counts"]))
