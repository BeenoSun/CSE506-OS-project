#!/usr/bin/python3
"""Export screened measurements for the two pinned 08 campaigns and new 09 runs."""
from contextlib import contextmanager
from functools import lru_cache
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import tempfile
import traceback

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path[:0] = [str(HERE), str(SCRIPTS)]

from benchmark_e2e_design import compositions
from benchmark_e2e_grade import frozen_reference
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from run_benchmark_cohort import directory
from scheduler_archive import scheduler_rows

PREVIOUS = Path("/var/lib/cse506-followup08")
OUTPUT = Path("/var/lib/cse506-followup09")
TASKS = Path("/var/lib/cse506-followup07/protocols/native-tools-v3-stable-home/tasks")
CAMPAIGNS = {"reliability-v2": "13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345",
             "heavy": "f7e4f43a8827a79cbc4dc81a7043b1033fcc879e132d16d77620cf9de48a790a"}
SESSION = re.compile(r"v2-[a-zA-Z0-9-]{1,90}")
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError)
HASH = re.compile(r"[0-9a-f]{64}")


def site(exc):
    frames = [frame for frame in traceback.extract_tb(exc.__traceback__)
              if Path(frame.filename).resolve().parent in (HERE, SCRIPTS)]
    info = {"exception": type(exc).__name__}
    if frames:
        info.update(module=Path(frames[-1].filename).stem, line=frames[-1].lineno)
    return info


def require(condition):
    if not condition:
        raise ValueError("unexpected archive evidence")


@contextmanager
def open_source(path, owner, max_bytes):
    require(path.is_absolute() and path.resolve(strict=True) == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == owner and info.st_nlink == 1 and
                info.st_size <= max_bytes and os.path.samestat(info, path.lstat()))
        yield stream


def json_rows(stream):
    while line := stream.readline(16 * 1024 * 1024 + 1):
        require(len(line) <= 16 * 1024 * 1024 and line.endswith(b"\n"))
        yield json.loads(line)


def read_rows(path, owner):
    with open_source(path, owner, 64 * 1024 * 1024) as source:
        return list(json_rows(source))


@lru_cache(maxsize=10)
def tape(instance):
    exchanges, fingerprint = read_tape_with_digest(TASKS / instance / "record-relay/tape.json",
                                                   instance, workflow_profile=PRACTICAL_PROFILE)
    require(fingerprint == frozen_reference(instance)[0])
    return exchanges


def primitive_events(journal, hooks, actions):
    """Keep actual acquisition clocks even when a phase or tool identity cannot be joined."""
    exchanges, hook_times, native_times = [], [], []
    for row in journal:
        if row.get("type") in ("exchange", "divergence"):
            fields = {k: row[k] for k in ("index", "request_ns", "headers_ns", "complete_ns", "rejected_ns")
                      if type(row.get(k)) is int and row[k] >= 0}
            frames = row.get("frames", [])
            fields["type"] = row["type"]
            # Full send-offset series pairs with the pinned tape's ordered frame labels/hashes.
            fields["frame_flush_offsets_ns"] = [f["actual_ns"] for f in frames
                                                 if type(f.get("actual_ns")) is int and f["actual_ns"] >= 0]
            exchanges.append(fields)
    for row in hooks:
        if row.get("event") in ("PreToolUse", "PostToolUse", "PreModelRequest", "PostModelRequest", "Stop"):
            entry = {k: row[k] for k in ("pid", "entry_ns", "write_ns") if type(row.get(k)) is int}
            entry["event"] = row["event"]
            for k in ("tool_use_id", "command_sha256", "decision_sha256", "request_key"):
                if isinstance(row.get(k), str) and HASH.fullmatch(row[k]):
                    entry[k] = row[k]
            hook_times.append(entry)
    for row in actions:
        if row.get("event") in ("item.started", "item.completed") and row.get("kind") in ("command_execution", "file_change"):
            entry = {"event": row["event"], "kind": row["kind"]}
            if type(row.get("ts_ns")) is int:
                entry["ts_ns"] = row["ts_ns"]
            if isinstance(row.get("item_id"), str) and re.fullmatch(r"item_[0-9]{1,12}", row["item_id"]):
                entry["item_id"] = row["item_id"]
            for k in ("command_sha256", "effect_sha256"):
                if isinstance(row.get(k), str) and HASH.fullmatch(row[k]):
                    entry[k] = row[k]
            native_times.append(entry)
    return {"relay": exchanges, "hooks": hook_times, "native": native_times}


def extract_trial(trial, private_dir, *, contention, origin, source=None):
    from transitions import extract_agent

    policy, session, group = (trial[k] for k in ("policy", "session_id", "composition"))
    require(SESSION.fullmatch(session) and policy in ("B1", "B2", "B3") and
            contention in ("low", "moderate", "high") and
            trial["assigned_ids"] == compositions()[group] and Path(private_dir).name == session)
    result = {k: trial[k] for k in ("trial_id", "session_id", "policy", "composition", "ok")}
    result.update(schema=1, source_snapshot_sha256=source, origin=origin, contention=contention,
                  repetition=trial.get("repetition"), stage=trial.get("stage", "trials"),
                  agents=[], pressure=trial.get("pressure", {}), background=trial.get("background", []))
    name = "e2e-" + session
    workload_uid, relay_uid = pwd.getpwnam("sun").pw_uid, pwd.getpwnam("nobody").pw_uid
    for agent in trial.get("agents", []):
        instance = agent["instance_id"]
        require(instance in trial["assigned_ids"])
        screened = {k: agent[k] for k in ("instance_id", "ok", "replay_ok", "grade_ok", "pid",
                                          "started_ns", "finished_ns") if k in agent}
        task = TASKS / instance
        client = task / "work" / (name + "-client")
        records, errors = {}, {}
        for key, path, owner in (("journal", task / (name + "-relay/journal.jsonl"), relay_uid),
                                 ("hooks", client / "hooks.jsonl", workload_uid),
                                 ("actions", client / "native-tools.jsonl", workload_uid)):
            try:
                records[key] = read_rows(path, owner)
            except ERRORS as exc:
                records[key] = []
                errors[key] = site(exc)
        screened["boundaries"] = primitive_events(records["journal"], records["hooks"], records["actions"])
        if errors:
            screened["boundary_source_errors"] = errors
        try:
            require(not errors)
            screened["measurements"] = extract_agent(tape(instance), records["journal"], records["hooks"],
                                                     records["actions"], agent)
        except ERRORS as exc:
            screened["measurements"] = {"status": "unavailable", "reason": type(exc).__name__,
                                         "site": site(exc), "events": [], "coverage": {}}
        result["agents"].append(screened)
    if policy == "B1":
        result["scheduler"] = {"status": "clean_eevdf_no_internal_trace"}
    else:
        try:
            with open_source(Path(private_dir) / "scheduler.jsonl", 0, 768 * 1024 * 1024) as stream:
                result["scheduler"] = scheduler_rows(json_rows(stream), trial)
        except ERRORS as exc:
            result["scheduler"] = {"status": "unavailable", "reason": type(exc).__name__, "site": site(exc),
                                   "queue_depth_summary": trial.get("policy_evidence", {}).get("queue_depths", {})}
    return result


def write_artifact(path, content, *, compressed):
    """Install a finished screened file atomically under the root-owned archive directory."""
    require(path.parent.resolve(strict=True) == path.parent and path.parent.stat().st_uid == 0
            and not path.parent.stat().st_mode & 0o022)
    data = (json.dumps(content, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if compressed:
        data = gzip.compress(data, compresslevel=5, mtime=0)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o444)
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
    return sha256(data).hexdigest()


def export_archives():
    require(os.geteuid() == 0)
    directory(OUTPUT, 0, 0, 0o711)
    archive = directory(OUTPUT / "archive", 0, 0, 0o755)
    extractor = sha256(b"".join(sha256((HERE / n).read_bytes()).digest()
                                 for n in ("archive.py", "scheduler_archive.py", "transitions.py"))).hexdigest()
    manifest = {"schema": 1, "extractor_sha256": extractor, "sources": dict(CAMPAIGNS), "trials": []}
    cached = {}
    if (archive / "manifest.json").is_file():
        with open_source(archive / "manifest.json", 0, 2 * 1024 * 1024) as f:
            previous = json.load(f)
        if all(previous.get(k) == v for k, v in manifest.items() if k != "trials"):
            cached = {r["session_id"]: r for r in previous["trials"]}
    for campaign, stamp in CAMPAIGNS.items():
        host = PREVIOUS / campaign
        with open_source(host / "status.json", 0, 16 * 1024 * 1024) as f:
            raw = f.read()
        require(sha256(raw).hexdigest() == stamp)
        state = json.loads(raw)
        for row in state["trials"]:
            session, contention = row["session_id"], row["contention"]
            require(SESSION.fullmatch(session))
            if campaign == "reliability-v2" and contention == "high":
                contention = "moderate"
            name = session + ".json.gz"
            if session in cached and cached[session].get("file") == name and (archive / name).is_file():
                with open_source(archive / name, 0, 64 * 1024 * 1024) as f:
                    if sha256(f.read()).hexdigest() == cached[session]["sha256"]:
                        manifest["trials"].append(cached[session])
                        continue
            try:
                data = extract_trial(row, host / "private" / session, contention=contention,
                                     origin="followup08-" + campaign, source=stamp)
            except ERRORS as exc:
                data = {"schema": 1, "trial_id": row["trial_id"], "session_id": session,
                        "source_snapshot_sha256": stamp, "archive_error": site(exc),
                        "scheduler": {"status": "unavailable"}, "agents": []}
            digest = write_artifact(archive / name, data, compressed=True)
            measurement_status = [a["measurements"]["status"] for a in data["agents"]]
            manifest["trials"].append({"trial_id": row["trial_id"], "session_id": session, "file": name,
                                       "sha256": digest, "scheduler_status": data["scheduler"]["status"],
                                       "transition_status": measurement_status})
            if len(manifest["trials"]) % 9 == 0:
                write_artifact(archive / "manifest.json", manifest, compressed=False)
                print(json.dumps({"archive_trials": len(manifest["trials"]), "archive_target": 81}), flush=True)
        write_artifact(archive / "manifest.json", manifest, compressed=False)
    return manifest


if __name__ == "__main__":
    if sys.argv[1:]:
        raise SystemExit("no arguments expected")
    export_archives()
