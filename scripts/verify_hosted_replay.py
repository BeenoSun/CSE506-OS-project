#!/usr/bin/env python3
"""Verify a hosted intervals recording and its anonymous native Codex replay offline."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from audit_replay_artifacts import audit_archive
from replay_fidelity import compare_stream_clocks
from replay_local_checks import compare_local
from replay_tape import frame_bytes, load_tape
from verify_real_demo import EvidenceError, only, read_jsonl, require
from verify_replay import bind_manifest, check_acquisition, check_batch_rows, read_json, verify_run


STAGES = (("record-intervals", "record", ("intervals",)),
          ("replay-intervals-1", "replay", ("intervals",)))
SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}")
TRANSPORT_SOURCES = {"scripts/replay_record.py", "scripts/replay_server.py",
                     "scripts/run_restricted_demo.py", "scripts/replay_tape.py", "scripts/run_hosted_replay.py"}


def check_hosted_manifest(manifest, imported=False):
    stages = STAGES[1:] if imported else STAGES
    check_batch_rows(manifest, stages)
    require(manifest.get("response_source") == ("imported_tapes" if imported else "authenticated_model")
            and manifest.get("imported_tapes") is imported
            and not any(manifest.get(k) for k in ("prefix_origins", "scripted_local_control"))
            and not any(k in manifest for k in ("local_model_process", "local_upstream_port"))
            and not any("origin" in row for row in manifest["runs"]),
            "wrong model source or unverified acquisition origin")
    require(set(manifest.get("tapes", {})) == {"intervals"}, "expected only the intervals tape")
    require(isinstance(manifest.get("model"), str) and re.fullmatch(r"gpt-[A-Za-z0-9][A-Za-z0-9._-]{0,89}", manifest["model"]),
            "invalid requested model identifier")
    require(all(manifest.get(k, {}).get("state") == "disabled" for k in ("state_before", "state_after")),
            "scheduler was active at a batch boundary")
    sources = manifest.get("acquisition_sha256", {})
    require(isinstance(sources, dict) and TRANSPORT_SOURCES <= sources.keys()
            and all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in sources.values())
            and sources["scripts/run_hosted_replay.py"] == manifest.get("driver_sha256"),
            "recording transport or driver source hashes are missing or inconsistent")


def check_request_limit(manifest, run, server, count):
    if "max_model_attempts_per_agent" in manifest or "max_requests" in server:
        cap = manifest.get("max_model_attempts_per_agent")
        require(type(cap) is int and 2 <= cap <= 16 and 1 <= count <= cap
                and type(run.get("max_model_attempts_per_agent")) is int
                and type(server.get("max_requests")) is int
                and cap == run["max_model_attempts_per_agent"] == server["max_requests"],
                "hosted request budget differs across manifest, CLI or endpoint")


def model_evidence(tape, requested):
    """Bind each hashed request to the alias and report returned envelope identifiers separately."""
    digest = sha256(json.dumps(requested, ensure_ascii=False).encode()).hexdigest()
    response_models = []
    for exchange in tape["exchanges"]:
        require(exchange["request"]["fields"].get("model") == digest,
                "requested model differs from native HTTP request")
        models = set()
        stream = b"".join(frame for _, frame in frame_bytes(exchange)).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        for event_block in stream.split(b"\n\n"):
            payload = b"\n".join(line[5:].lstrip(b" ") for line in event_block.splitlines()
                                 if line.startswith(b"data:"))
            if not payload or payload == b"[DONE]":
                continue
            event = json.loads(payload)
            if event.get("type") in ("response.created", "response.in_progress", "response.completed"):
                name = event.get("response", {}).get("model")
                if name is not None:
                    require(isinstance(name, str) and SLUG.fullmatch(name), "invalid response model identifier")
                    models.add(name)
        require(len(models) <= 1, "conflicting returned model identifiers within an exchange")
        response_models.append(next(iter(models), None))
    return {"requested": requested, "returned_by_exchange": response_models}


def verify_hosted(directory, reference=None):
    directory = Path(directory)
    require(directory.is_dir() and not directory.is_symlink() and not (directory / "batch.json").is_symlink(),
            "invalid acquisition directory or manifest link")
    manifest = read_json(directory / "batch.json")
    imported = reference is not None
    check_hosted_manifest(manifest, imported)
    stages = STAGES[1:] if imported else STAGES
    expected_names = {"batch.json", "streams", "tapes", *(name for name, _, _ in stages)}
    require({entry.name for entry in directory.iterdir()} == expected_names
            and {entry.name for entry in (directory / "streams").iterdir()} == {row[0] for row in stages}
            and all({entry.name for entry in (directory / name / "agents").iterdir()} == {"1"}
                    for name, _, _ in stages), "hosted archive contains unexpected trials or agents")
    for stage, _, _ in stages:
        require({p.name for p in (directory / "streams" / stage).iterdir()} == {"intervals.jsonl"},
                "unexpected hosted stream journal")
        implementation = directory / stage / "agents" / "1" / "implementation"
        require({p.name for p in implementation.iterdir()} == {"intervals.py"}, "unexpected public implementation artifact")
    audit = audit_archive(directory)
    require(audit["ok"], "artifact privacy or integrity screening failed")
    tape_path = directory / "tapes" / "intervals.json"
    tape = load_tape(tape_path)
    models = model_evidence(tape, manifest["model"])
    signatures = {"intervals": audit["tapes"]["intervals"]["sha256"]}
    runs = []
    if imported:
        reference = Path(reference)
        require(reference.resolve() != directory.resolve(), "reference must be a separate hosted recording")
        require(manifest.get("reference_manifest_sha256") == sha256((reference / "batch.json").read_bytes()).hexdigest(),
                "original hosted manifest digest differs")
        original = verify_hosted(reference)
        require(original["tape_sha256"] == signatures["intervals"] and original["model_identity"] == models,
                "imported tape or requested model differs from hosted recording")
        runs.append(original["runs"][0])
    for name, mode, workloads in stages:
        record = mode == "record"
        raw_run = read_json(directory / name / "run.json")
        require(raw_run.get("hosted_tool_scope") == "native-fixture-v1",
                "hosted run lacks the native fixture-only tool profile")
        journal = directory / "streams" / name / "intervals.jsonl"
        startup = only(read_jsonl(journal), "server_start")
        check_request_limit(manifest, raw_run, startup, len(tape["exchanges"]))
        require(startup.get("source") == ("chatgpt_responses" if record else "tape"),
                "wrong upstream or replay source")
        run = verify_run(directory, name, mode, workloads, {"intervals": tape_path}, authenticated_record=record)
        bind_manifest(manifest, run, signatures)
        check_acquisition(directory, name, manifest)
        agent = run["workloads"]["intervals"]
        require(agent["local"]["fixture_profile"] is None, "expected the original public intervals fixture")
        require(any(call["shell_command_digest_checked"] for call in agent["model_to_tool"]),
                "no model-issued shell command matched a real shell invocation")
        require(read_json(directory / name / "result.json").get("state_after") == "disabled",
                "scheduler did not detach after trial")
        runs.append(run)
    first, second = runs
    recorded, replayed = (r["workloads"]["intervals"] for r in runs)
    require(first["codex_version"] == second["codex_version"] and first["loader_sha256"] == second["loader_sha256"],
            "replay changed the Codex CLI or scheduler build")
    # Monotonic clocks and process start ticks are comparable only on the original boot.
    if not imported:
        require(recorded["local"]["finished_ns"] <= replayed["local"]["started_ns"],
                "replay ran before recording completed")
        require((recorded["stream"]["server_pid"], recorded["stream"]["server_start_ticks"])
                != (replayed["stream"]["server_pid"], replayed["stream"]["server_start_ticks"]),
                "replay reused the recording endpoint process")
    kernel = second["kernel"]["agents"][0]
    require(kernel["both_signals_observed"] and replayed["tcp_during_exchange"]["between_request_and_last_flush"] > 0,
            "replay lacks both genuine readiness signals or a TCP wake within a request")
    return {"ok": True, "response_source": "authenticated_model", "model_identity": models,
            "tape_sha256": signatures["intervals"], "archive_screening": audit,
            "local_comparison": compare_local(recorded["local"], replayed["local"]),
            "request_clock_comparison": compare_stream_clocks(recorded["stream"], replayed["stream"]),
            "runs": runs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--reference", type=Path, help="original complete hosted batch for replay-only evidence")
    parser.add_argument("--output", type=Path, help="write a sanitized report outside the acquisition archive")
    args = parser.parse_args()
    if args.output and any(args.output.resolve().is_relative_to(p.resolve()) for p in (args.directory, args.reference) if p):
        parser.error("write verification output outside the acquisition archive")
    try:
        report = verify_hosted(args.directory, args.reference)
    except (ValueError, OSError, TypeError, IndexError, KeyError) as error:
        reason = str(error) if isinstance(error, EvidenceError) else type(error).__name__
        print(json.dumps({"ok": False, "error": reason}), file=sys.stderr)
        return 1
    payload = json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(payload)
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
