"""Seal the two observed directory-listing differences in stable-home Matplotlib replays."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time

from benchmark_listing_capture import COMMAND_SHA256, WORKSPACE
from benchmark_listing_match import LONG_DIRECTORY, ROLES, listing_spans, load_listing_proof
from benchmark_protocol import NATIVE_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from benchmark_tape import read_tape_with_digest
from restricted_hook import digest
from verify_api_usage import completed_response


def _check(value, reason):
    if not value:
        raise ValueError("private listing proof: " + reason)


def _read(path, owner, *, lines=False):
    _check(path.resolve(strict=True) == path, "unexpected path")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        _check(stat.S_ISREG(info.st_mode) and info.st_uid == owner and info.st_nlink == 1 and
               stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 32 << 20, "private input metadata")
        data = handle.read(info.st_size + 1)
        _check(len(data) == info.st_size, "private input changed")
    return ([json.loads(line) for line in data.splitlines()] if lines else json.loads(data)), info


def _minutes(timestamp_ns, radius):
    return sorted({time.strftime("%H:%M", time.localtime(timestamp_ns / 1e9 + offset * 60))
                   for offset in range(-radius, radius + 1)})


def reconstruct(captured, output_hash, tool_minutes, checkout_minutes):
    """Recover a candidate only when the five role-bound fields reproduce the complete original hash."""
    lines = captured.decode("ascii").splitlines(keepends=True)
    fields = [(i, match["name"], match.span("minute")) for i, line in enumerate(lines)
              if (match := LONG_DIRECTORY.fullmatch(line.removesuffix("\n")))]
    _check([name for _, name, _ in fields] == ROLES, "listing row identities")
    i, j, k, p, q = [row[0] for row in fields]
    _check(i > 0 and j == i + 1 and k == j + 1 and p == k + 2 and q == p + 1 and
           lines[i - 1].startswith("total ") and lines[p - 1].startswith("total "), "listing shape")
    for generated in tool_minutes:
        for checkout in checkout_minutes:
            attempt = list(lines)
            for line, role, (start, end) in fields:
                attempt[line] = lines[line][:start] + (checkout if role == "workspace" else generated) + lines[line][end:]
            result = "".join(attempt)
            if sha256(result.encode("ascii")).hexdigest() == output_hash:
                return result
    raise ValueError("private listing proof: native output did not reproduce")


def _native(work, mode, uid, position=4, command_hash=COMMAND_SHA256):
    items, info = _read(work / (mode + "-client") / "native-tools.jsonl", uid, lines=True)
    closed = [row for row in items if row["event"] == "item.completed"]
    _check(len(closed) >= position and (mode == "record" or len(closed) == position), "native action count")
    _check(all(row["kind"] == "command_execution" for row in closed[:position]) and
           closed[position - 1]["exit_code"] == 0 and closed[position - 1]["status"] == "completed" and
           closed[position - 1]["command_sha256"] == command_hash, "native action source")
    clock = info.st_mtime_ns - items[-1]["ts_ns"]
    return closed[:position], _minutes(clock + closed[position - 1]["ts_ns"], 2), _minutes(clock + items[0]["ts_ns"], 4)


def _divergence(rows, exchanges, key, *, prior=None):
    index = 5 if prior else 4
    _check(rows[0]["type"] == "server_start" and rows[0]["source"] == "tape" and
           rows[0]["workflow_profile"] == NATIVE_PROFILE and all(r["mode"] == "replay" for r in rows),
           "replay source")
    seen = [r["index"] for r in rows if r["type"] == "exchange"]
    errors = [r for r in rows if r["type"] == "divergence"]
    _check(seen == list(range(index)) and len(errors) == 1 and rows[-1]["type"] == "summary" and
           rows[-1]["ok"] is False and rows[-1]["outbound_post_attempts"] == 0, "failed replay identity")
    error = errors[0]
    _check(error["index"] == index and error["reason"] == "request_signature_mismatch" and
           sorted(error["fields"]) == (["input[12]", "input[14]", "tool_results"] if prior else ["input[12]", "tool_results"]), "failed replay signature")
    a, b = exchanges[index]["request_components"], error["request_components"]
    _check(a.keys() == b.keys() and all(a[k] == b[k] for k in a if k != "tool_results"),
           "other replay components changed")
    old, new = a["tool_results"], b["tool_results"]
    _check(len(old) == len(new) == index and old[:3] == new[:3] and all(
        r["call_id_sha256"] == key and r["status"] == "executed_success" for r in (old[-1], new[-1])),
        "unrelated tool result changed")
    if prior:
        # The failed sixth request includes the same old fourth result as the successful fifth request.
        accepted, = [r for r in rows if r["type"] == "exchange" and r["index"] == 4]
        _check(accepted["historical_listing_call_ids"] == [prior["call_id_sha256"]] and
               accepted["request_components"] == exchanges[4]["request_components"] and
               accepted["observed_request_components"]["tool_results"][3] == new[3] and
               old[3]["call_id_sha256"] == new[3]["call_id_sha256"] == prior["call_id_sha256"] and
               old[3]["status"] == new[3]["status"] == "executed_success", "prior result changed")
    return old[-1]["output_sha256"], new[-1]["output_sha256"]


def _capture(workspace, command):
    owner = workspace.lstat()
    process = subprocess.run(["/usr/bin/python3", "-IB", str(Path(__file__).with_name("benchmark_listing_capture.py"))],
                             cwd=workspace, user=owner.st_uid, group=owner.st_gid, extra_groups=[], close_fds=True,
                             env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, start_new_session=True,
                             input=json.dumps({"workspace": str(workspace), "command": command}).encode(),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45)
    _check(process.returncode == 0 and 0 < len(process.stdout) < 2 << 20, "unprivileged capture")
    return process.stdout


def _validate_existing(path, stamp, exchanges, count):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        _check(stat.S_IMODE(os.fstat(handle.fileno()).st_mode) == 0o400, "proof permissions")
        witnesses = load_listing_proof(handle.fileno(), stamp, exchanges)
        _check(len(witnesses) == count, "incomplete proof")
        return json.load(handle)["observations"]


def ensure_listing_proof(paths, *, count=1):
    """Authenticate both historical outputs before the failed replay's files are archived."""
    task = WORKSPACE.parent.parent
    _check(os.getuid() == os.geteuid() == 0 and paths.workspace == WORKSPACE and paths.work == WORKSPACE.parent
           and paths.task == task and paths.tape == task / "record-relay/tape.json" and
           paths.instance == task.name and task.resolve(strict=True) == task and task.stat().st_uid == 0 and
           not task.stat().st_mode & 0o022, "untrusted task")
    _check(type(count) is int and count in (1, 2), "unsupported proof count")
    index = count + 2
    output = task / ("listing-proof-2.json" if count == 2 else "listing-proof.json")
    exchanges, stamp = read_tape_with_digest(paths.tape, paths.instance, workflow_profile=NATIVE_PROFILE)
    prior = _validate_existing(task / "listing-proof.json", stamp, exchanges, 1) if count == 2 else []
    if os.path.lexists(output):
        existing = _validate_existing(output, stamp, exchanges, count)
        _check(existing[:-1] == prior, "previous proof differs")
        return output
    verified, _ = _read(task / "record-verification.json", 0)
    _check(verified["ok"] is True and verified["instance_id"] == paths.instance and
           verified["native_home_layout"] == STABLE_NATIVE_HOME_LAYOUT and verified["recording_sha256"] == stamp,
           "original verification")
    calls = [item for item in completed_response(exchanges[index])["output"] if item["type"].endswith("_call")]
    _check(len(calls) == 1 and calls[0]["type"] == "function_call" and
           calls[0]["name"] in ("functions.exec_command", "exec_command"), "original shell decision")
    args = json.loads(calls[0]["arguments"])
    command, key = args["cmd"], digest(calls[0]["call_id"])
    command_hash = sha256(command.encode()).hexdigest()
    if count == 2:
        from benchmark_listing_capture import FIFTH_COMMAND_SHA256
        expected_hash = FIFTH_COMMAND_SHA256
    else:
        expected_hash = COMMAND_SHA256
    _check(command_hash == expected_hash and args.get("max_output_tokens") == (2800 if count == 2 else None),
           "original command identity")
    relay_uid = paths.tape.lstat().st_uid
    journal, _ = _read(task / "replay-relay/journal.jsonl", relay_uid, lines=True)
    old_result, new_result = _divergence(journal, exchanges, key, prior=prior[0] if prior else None)
    uid = WORKSPACE.lstat().st_uid
    _check(uid not in (0, relay_uid), "workload owner")
    old, old_tool, old_checkout = _native(paths.work, "record", uid, index + 1, command_hash)
    new, new_tool, new_checkout = _native(paths.work, "replay", uid, index + 1, command_hash)
    for i, (a, b) in enumerate(zip(old, new, strict=True)):
        _check(all(a[k] == b[k] for k in ("kind", "status", "exit_code", "command_sha256")) and
               (a["output_sha256"] == b["output_sha256"]) == (i < 3), "historical native outcomes")
    if prior:
        accepted, = [r for r in journal if r["type"] == "exchange" and r["index"] == 4]
        attestation, = accepted["historical_listing_raw"]
        _check(attestation["call_id_sha256"] == prior[0]["call_id_sha256"] and
               attestation["output_sha256"] == new[3]["output_sha256"] and
               old[3]["output_sha256"] == prior[0]["record_output_sha256"], "prior native output changed")
    captured = _capture(WORKSPACE, command)
    if count == 1:
        original = reconstruct(captured, old[-1]["output_sha256"], old_tool, old_checkout)
        repeated = reconstruct(captured, new[-1]["output_sha256"], new_tool, new_checkout)
        _check(len(listing_spans(original, repeated)) == 5, "unrelated native output changed")
    else:
        from benchmark_listing_clock import reconstruct_fifth
        original = reconstruct_fifth(captured, old[-1]["output_sha256"], old_tool)
        repeated = reconstruct_fifth(captured, new[-1]["output_sha256"], new_tool)
    from benchmark_listing_model import verify_structured_pair
    verify_structured_pair(command, calls[0]["call_id"], original, repeated, old_result, new_result)
    observation = dict(index=index, command_sha256=command_hash, call_id_sha256=key,
                       record_output=original, replay_output=repeated,
                       record_output_sha256=old[-1]["output_sha256"], replay_output_sha256=new[-1]["output_sha256"])
    with tempfile.NamedTemporaryFile(dir=task, prefix=".listing-proof-", delete=False) as handle:
        tmp = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), 0o400)
            handle.write(json.dumps(dict(version=1, tape_sha256=stamp, observations=[*prior, observation])).encode())
            handle.flush()
            os.fsync(handle.fileno())
            _validate_existing(tmp, stamp, exchanges, count)
            os.link(tmp, output)
        finally:
            tmp.unlink(missing_ok=True)
    directory = os.open(task, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return output
