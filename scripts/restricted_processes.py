#!/usr/bin/env python3
"""Bounded, content-free process-tree sampling and identity-checked cleanup.

Sampling traverses only a specified root and the children of its Linux threads.
It is a point-in-time inventory: a short-lived/reparented descendant may evade a
sample. A complete sample does not prove that no background work ever existed.
No command line, environment, file contents, or full executable path is retained.
"""
import os
from pathlib import Path
import signal
import time

MAX_PROCESSES = 256
MAX_THREADS_PER_PROCESS = 256
MAX_CHILD_FILE_BYTES = 65536


def _stat(pid):
    value = Path(f"/proc/{pid}/stat").read_text()
    fields = value.rsplit(")", 1)[1].split()
    return {"pid": pid, "ppid": int(fields[1]), "pgrp": int(fields[2]),
            "session": int(fields[3]), "start_ticks": int(fields[19])}


def _uids(pid):
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("Uid:"):
            values = line.split()
            return int(values[1]), int(values[2])
    raise ValueError("uid metadata missing")


def process_metadata(pid):
    """Read only allowlisted identity/scheduling fields, bracketing PID lifetime."""
    before = _stat(pid)
    uid, euid = _uids(pid)
    result = {**before, "uid": uid, "euid": euid,
              "policy": os.sched_getscheduler(pid),
              "exe": Path(os.readlink(f"/proc/{pid}/exe")).name}
    after = _stat(pid)
    if before["start_ticks"] != after["start_ticks"]:
        raise ProcessLookupError("process lifetime changed")
    return result


def _error(pid, stage, exception):
    # Exception text can include paths or other uncontrolled data; omit it.
    return {"pid": pid, "stage": stage, "error_class": type(exception).__name__}


def snapshot_tree(root_pid, max_processes=MAX_PROCESSES):
    """Return a bounded root-and-descendant inventory, including sampling gaps."""
    if type(root_pid) is not int or root_pid <= 1:
        raise ValueError("root PID must be an integer greater than one")
    if type(max_processes) is not int or not 1 <= max_processes <= MAX_PROCESSES:
        raise ValueError("process bound must be between one and 256")
    result = {"type": "process_tree_snapshot", "root_pid": root_pid,
              "ts_ns": time.monotonic_ns(), "processes": [],
              "truncated": False, "errors": [], "complete": False}
    pending, seen = [(root_pid, None)], set()
    while pending:
        pid, expected_parent = pending.pop(0)
        if pid in seen:
            continue
        if len(seen) >= max_processes:
            result["truncated"] = True
            break
        seen.add(pid)
        try:
            metadata = process_metadata(pid)
        except (OSError, ValueError, IndexError) as exc:
            result["errors"].append(_error(pid, "metadata", exc))
            continue
        if expected_parent is not None and metadata["ppid"] != expected_parent:
            result["errors"].append({"pid": pid, "stage": "parent_changed",
                                     "error_class": "ProcessLookupError"})
            continue
        result["processes"].append(metadata)
        try:
            threads = sorted(Path(f"/proc/{pid}/task").iterdir(), key=lambda p: int(p.name))
        except (OSError, ValueError) as exc:
            result["errors"].append(_error(pid, "threads", exc))
            continue
        if len(threads) > MAX_THREADS_PER_PROCESS:
            result["truncated"] = True
        children = set()
        for thread in threads[:MAX_THREADS_PER_PROCESS]:
            try:
                with (thread / "children").open() as stream:
                    content = stream.read(MAX_CHILD_FILE_BYTES + 1)
                if len(content) > MAX_CHILD_FILE_BYTES:
                    result["truncated"] = True
                    # Do not parse a potentially truncated last PID.
                    content = content[:MAX_CHILD_FILE_BYTES].rsplit(" ", 1)[0]
                children.update(int(child) for child in content.split())
            except (OSError, ValueError) as exc:
                result["errors"].append(_error(pid, "children", exc))
        for child in sorted(children):
            if child not in seen:
                # Bound the traversal queue as well as the final inventory.
                if len(seen) + len(pending) >= max_processes:
                    result["truncated"] = True
                    break
                pending.append((child, pid))
    result["complete"] = not result["truncated"] and not result["errors"]
    return result


def cleanup_sampled(samples, root_pid, include_root=False):
    """SIGKILL only sampled lifetimes still alive after process-group cleanup.

    Accept a snapshot object or an accumulated list of its process metadata.
    pidfds pin the signalled process; if unavailable, report the gap without a
    racy numeric-PID kill fallback. The supplied root is excluded by default.
    """
    if type(root_pid) is not int or root_pid <= 1:
        raise ValueError("root PID must be an integer greater than one")
    if isinstance(samples, dict):
        if samples.get("root_pid") != root_pid:
            raise ValueError("snapshot belongs to a different root")
        samples = samples.get("processes", [])
    result = {"type": "sampled_descendant_cleanup", "root_pid": root_pid,
              "ts_ns": time.monotonic_ns(), "include_root": bool(include_root),
              "killed": [], "gone": [], "identity_mismatch": [], "skipped": [], "errors": []}
    seen = set()
    for sample in samples:
        pid, ticks = sample.get("pid"), sample.get("start_ticks")
        if type(pid) is not int or pid <= 1 or type(ticks) is not int or ticks <= 0:
            result["skipped"].append({"pid": pid if type(pid) is int else None, "reason": "invalid_identity"})
            continue
        if (pid, ticks) in seen:
            continue
        seen.add((pid, ticks))
        if pid == root_pid and not include_root:
            continue
        identity = {"pid": pid, "start_ticks": ticks}
        if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
            result["skipped"].append({**identity, "reason": "pidfd_unavailable"})
            continue
        descriptor = None
        try:
            descriptor = os.pidfd_open(pid)
            current = _stat(pid)
            uid, euid = _uids(pid)
            if current["start_ticks"] != ticks or uid != sample.get("uid") or euid != sample.get("euid"):
                result["identity_mismatch"].append(identity)
                continue
            signal.pidfd_send_signal(descriptor, signal.SIGKILL)
            result["killed"].append(identity)
        except ProcessLookupError:
            result["gone"].append(identity)
        except FileNotFoundError:
            result["gone"].append(identity)
        except (OSError, ValueError, IndexError) as exc:
            result["errors"].append(_error(pid, "cleanup", exc))
        finally:
            if descriptor is not None:
                os.close(descriptor)
    return result
