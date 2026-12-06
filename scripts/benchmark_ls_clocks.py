"""Extract private native result witnesses and approximate checkout clocks for an offline diagnostic."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile

from benchmark_native_actions import MAX_DELIVERY_LAG_NS, SHA256, _cli_pairs


MINUTE_NS = 60_000_000_000
INSTANCE = re.compile(r"[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+-[1-9][0-9]*")
STABLE_ROOT = Path("/var/lib/cse506-followup07/protocols/native-tools-v3-stable-home")


def _regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, "rb")
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
        stream.close()
        raise ValueError("unexpected private diagnostic source")
    return stream


def _journal(path):
    with _regular(path) as stream:
        info = os.fstat(stream.fileno())
        if info.st_size > 128 * 1024 * 1024:
            raise ValueError("oversized diagnostic input")
        rows = [json.loads(line) for line in stream]
        end = os.fstat(stream.fileno())
        if (info.st_size, info.st_mtime_ns) != (end.st_size, end.st_mtime_ns):
            raise ValueError("diagnostic input is still changing")
        return rows, info.st_mtime_ns


def _minutes(anchors):
    return sorted({minute + delta for minute in anchors for delta in range(-2, 3)})


def _hook_pairs(hooks):
    opened, closed = {}, {}
    for row in hooks:
        if row.get("tool_name") != "Bash" or row.get("event") not in ("PreToolUse", "PostToolUse"):
            continue
        key = row.get("tool_use_id")
        if not isinstance(key, str) or not SHA256.fullmatch(key):
            continue
        target = opened if row["event"] == "PreToolUse" else closed
        if key in target:
            raise ValueError("duplicate native hook identity")
        target[key] = row
    return [(pre, closed[key]) for key, pre in opened.items() if key in closed]


def _corroborates(pre, post, start, end):
    for row in (pre, post):
        guard = row.get("guard", {})
        if (row.get("valid_json") is not True or row.get("synthetic") is True or guard.get("violations")
                or any(guard.get(k) for k in ("model_overlap", "tool_overlap", "phase_overlap"))
                or row.get("command_sha256") != end["command_sha256"]):
            return False
    return (pre["guard"].get("decision") == "allow" and post["guard"].get("decision") in ("allow", "observe")
            and post.get("tool_response_present") is True
            and all(isinstance(pre.get(k), str) and SHA256.fullmatch(pre[k]) and pre[k] == post.get(k)
                    for k in ("tool_key", "request_key"))
            and pre["entry_ns"] <= start["ts_ns"] <= end["ts_ns"] <= post["entry_ns"] + MAX_DELIVERY_LAG_NS)


def shell_clocks(directory, command_sha256=None):
    """Return completed shell effects, their hook correlations and Unix-minute search windows."""
    if command_sha256 is not None and not SHA256.fullmatch(command_sha256):
        raise ValueError("invalid requested command digest")
    directory = Path(directory)
    hooks, hooks_mtime = _journal(directory / "hooks.jsonl")
    native, native_mtime = _journal(directory / "native-tools.jsonl")
    if not hooks or not native:
        raise ValueError("missing native timing anchors")
    offsets = {"native": native_mtime - native[-1]["ts_ns"], "hooks": hooks_mtime - hooks[-1]["write_ns"]}
    if abs(offsets["native"] - offsets["hooks"]) > MINUTE_NS:
        raise ValueError("native and hook clocks disagree")
    pairs = _hook_pairs(hooks)
    receipts = []
    for index, (start, end) in enumerate(_cli_pairs(native, native[0]["ts_ns"], native[-1]["ts_ns"])):
        if end["kind"] != "command_execution" or command_sha256 not in (None, end["command_sha256"]):
            continue
        times = [(row["ts_ns"] + offset) // MINUTE_NS for row in (start, end) for offset in offsets.values()]
        matched = [a["tool_use_id"] for a, b in pairs if _corroborates(a, b, start, end)]
        receipt = {key: end[key] for key in ("kind", "status", "command_sha256", "output_sha256", "exit_code")}
        receipt.update(index=index, start_minute=min(times), end_minute=max(times),
                       minute_candidates=_minutes(times), corroborated=len(matched) == 1)
        if len(matched) == 1:
            receipt["call_id_sha256"] = matched[0]
        receipts.append(receipt)
    return {"actions": receipts, "clock_offsets_ns": offsets,
            "first_hook_minute": (hooks[0]["entry_ns"] + offsets["hooks"]) // MINUTE_NS}


def _checkout_minutes(checkout, first_hook_minute):
    # Only repository creation evidence is needed. Do not traverse solution files,
    # list untracked entries, or retain ref names, paths or object identifiers.
    git = checkout / ".git"
    if git.resolve(strict=True) != git or checkout.resolve(strict=True) != checkout:
        raise ValueError("unexpected checkout layout")
    with _regular(git / "HEAD") as head:
        markers = {"head_file_mtime": os.fstat(head.fileno()).st_mtime_ns // MINUTE_NS}
    with _regular(git / "index") as index:
        prefix = index.read(28)
    if len(prefix) == 28:
        magic, version, count, _, _, seconds, nanos = struct.unpack(">4s6I", prefix)
        if magic == b"DIRC" and version in (2, 3, 4) and count and nanos < 1_000_000_000:
            markers["first_index_entry"] = seconds // 60
    try:
        with _regular(git / "logs/HEAD") as log:
            reflog = log.readline(4096)
        match = re.search(rb" ([0-9]{9,12}) [+-][0-9]{4}\t", reflog)
        if match:
            markers["initial_reflog"] = int(match[1]) // 60
    except FileNotFoundError:
        pass
    # Exclude marker updates after measurement or unrelated commit dates. These
    # are candidate clocks; only an already sealed native output digest proves a hit.
    before = {k: v for k, v in markers.items() if first_hook_minute - 60 <= v <= first_hook_minute}
    return {"markers": before, "minute_candidates": _minutes(before.values())}


def trial_clocks(work, command_sha256=None):
    work = Path(work)
    if work != work.resolve(strict=True) or work.stat().st_uid != os.geteuid():
        raise ValueError("unexpected trial work directory")
    archives = [p for p in work.glob("workspace-previous-*") if re.fullmatch(r"workspace-previous-[0-9]+", p.name)]
    result = {}
    for name in ("record", "replay"):
        arm = shell_clocks(work / (name + "-client"), command_sha256)
        # After a single replay the coordinator retains exactly the original
        # checkout by rename. Multiple previous checkouts are ambiguous.
        checkout = (archives[0] if len(archives) == 1 else None) if name == "record" else work / "workspace"
        arm["checkout"] = (_checkout_minutes(checkout, arm["first_hook_minute"]) if checkout is not None
                           else {"markers": {}, "minute_candidates": []})
        result[name] = arm
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=STABLE_ROOT)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("run as the trial owner")
    snapshot = json.loads((args.root / "reports/status.json").read_bytes())
    result = {"version": 1, "clock_unit": "unix_minutes", "instances": {}}
    for candidate in snapshot["candidates"]:
        if candidate.get("replay") != "failed" or not INSTANCE.fullmatch(candidate["instance_id"]):
            continue
        instance = candidate["instance_id"]
        result["instances"][instance] = trial_clocks(args.root / "tasks" / instance / "work")
    with tempfile.NamedTemporaryFile(dir=args.output.parent, mode="w", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(result, stream, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, args.output)
        finally:
            temporary.unlink(missing_ok=True)
    print(json.dumps({"failed_replays": len(result["instances"])}))


if __name__ == "__main__":
    main()
