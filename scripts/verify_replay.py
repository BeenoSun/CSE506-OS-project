#!/usr/bin/env python3
"""Independently verify a recorded/replayed Codex workload from retained evidence."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from verify_process_preference import verify_trial as verify_policy
from verify_real_demo import EvidenceError, integer, only, read_jsonl, require


# Check the declared study design independently of the acquisition code.
RUNS = (
    ("record-intervals", "record", ("intervals",)),
    ("replay-intervals-1", "replay", ("intervals",)),
    ("replay-intervals-2", "replay", ("intervals",)),
    ("record-ledger", "record", ("ledger",)),
    ("replay-pair-1", "replay", ("intervals", "ledger")),
    ("replay-pair-2", "replay", ("intervals", "ledger")),
)


def read_json(path):
    return json.loads(path.read_text())


def check_batch_rows(manifest, runs):
    require(manifest.get("ok") is True, "batch acquisition failed")
    actual = manifest.get("runs")
    require(isinstance(actual, list) and len(actual) == len(runs), "unexpected number of runs")
    for row, (name, mode, workloads) in zip(actual, runs):
        require(row.get("name") == name and row.get("mode") == mode and row.get("ok") is True
                and row.get("workloads") == list(workloads), "a run differs from the study design")


def bind_requests(hooks, stream):
    """Bind endpoint exchanges to individual Codex request hook intervals by monotonic timestamps."""
    starts = [row for row in hooks if row["event"] == "PreModelRequest"]
    ends = [row for row in hooks if row["event"] == "PostModelRequest"]
    requests = stream["requests"]
    require(len(starts) == len(ends) == len(requests) > 0, "hook and HTTP request counts differ")
    observations = []
    for start, end, exchange in zip(starts, ends, requests):
        require(start["request_key"] == end["request_key"] and end.get("status") == "completed"
                and end.get("error_present") is False, "no successful hook interval for this HTTP exchange")
        require(start["entry_ns"] <= exchange["request_ns"] <= exchange["first_frame_ns"] <= end["entry_ns"],
                "HTTP request or first frame outside its own Codex request hooks")
        # The HTTP server can finish trailing framing after the consumer acts on response.completed.
        observations.append({
            "index": exchange["index"], "pre_hook_to_post_received_ns": exchange["request_ns"] - start["entry_ns"],
            "last_flush_to_post_hook_ns": end["entry_ns"] - exchange["last_frame_ns"],
        })
    return observations


def bind_tcp_windows(hooks, stream, traces):
    """Locate classified wakes within each independently timed HTTP exchange."""
    windows = {}
    for hook, exchange in zip((h for h in hooks if h["event"] == "PreModelRequest"), stream["requests"], strict=True):
        opening = [b for b in hook["bridges"] if b["action"] == "BEGIN" and b["phase"] == "model"]
        require(len(opening) == 1, "request lacks its authenticated kernel observation window")
        windows[opening[0]["window_id"]] = exchange
    counts = {"classified": 0, "between_request_and_last_flush": 0, "endpoint_lifetime": 0,
              "endpoint_lifetime_between_request_and_last_flush": 0}
    active_requests = set()
    for row in traces:
        if (row.get("type") != "runtime_trace" or row["kind"] != "enqueue"
                or row["wake_candidate"] != 1 or row["window_id"] not in windows):
            continue
        exchange = windows[row["window_id"]]
        during = exchange["request_ns"] <= row["waking_ns"] <= exchange["last_frame_ns"]
        endpoint = (row["waker_pid"], row["waker_start_ticks"]) == (stream["server_pid"], stream["server_start_ticks"])
        counts["classified"] += 1
        counts["between_request_and_last_flush"] += int(during)
        counts["endpoint_lifetime"] += int(endpoint)
        counts["endpoint_lifetime_between_request_and_last_flush"] += int(endpoint and during)
        if during:
            active_requests.add(exchange["index"])
    counts["requests_with_a_wake_during_exchange"] = len(active_requests)
    return counts


def overlap_ns(spans):
    return max(0, min(end for _, end in spans) - max(start for start, _ in spans))


def verify_run(directory, name, mode, workloads, tapes, *, authenticated_record=None, private_controls=False):
    from replay_fidelity import stream_report
    from replay_kernel_evidence import audit_replay_kernel
    from verify_restricted_demo import lease_coverage
    from replay_local_checks import bind_tape_tools, local_agent

    trial = directory / name
    run = read_json(trial / "run.json")
    require(run.get("workloads") == list(workloads) and run.get("model_transport") == "local-responses-http"
            and type(run.get("record_model")) is bool and (mode == "record" or not run["record_model"])
            and (authenticated_record is None or run["record_model"] is authenticated_record),
            "trial requires the expected local model endpoints and fixture order")
    traces = read_jsonl(trial / "scheduler.jsonl")
    policy = verify_policy(trial)
    require(policy["mode"] == "refined" and policy["target_count"] == len(workloads),
            "trial did not run the Follow-up 03 refined policy on all requested agents")
    loader = policy["signal_verification"]["runtime_source_sha256"]["build/scx_agent"]
    agents, identities, results, task_spans, stream_spans = [], {}, {}, [], []
    for agent_id, workload in enumerate(workloads, 1):
        agent_dir = trial / "agents" / str(agent_id)
        tasks, hooks = read_jsonl(agent_dir / "tasks.jsonl"), read_jsonl(agent_dir / "hooks.jsonl")
        agents.append({"tasks": tasks, "hooks": hooks})
        local = local_agent(trial, agent_id)
        journal = directory / "streams" / name / (workload + ".jsonl")
        ready = only(read_jsonl(journal), "server_start")
        require(ready.get("mode") == mode and ready.get("uid") == run.get("uid") and integer(ready.get("uid"), 1)
                and integer(ready.get("pid"), 1) and integer(ready.get("start_ticks"), 1),
                "invalid endpoint process lifetime or privileges")
        if mode == "record" and authenticated_record is not None:
            expected_source = "chatgpt_responses" if authenticated_record else "local_responses"
            require(ready.get("source") == expected_source, "recording endpoint did not use the declared upstream")
        if mode == "replay" and "source" in ready:
            require(ready["source"] == "tape", "replay endpoint did not read the declared tape")
        coordinator = only(tasks, "task_start")["pid"]
        identities[coordinator] = (ready["pid"], ready["start_ticks"])
        stream = stream_report(tapes[workload], journal, mode=mode, workload_cpu=run["cpu"],
                               private_controls=private_controls)
        require(stream["workload"] == workload and stream["cpu_affinity"] == ready["cpu_affinity"],
                "wrong tape or changed endpoint CPU affinity")
        hook_join = bind_requests(hooks, stream)
        terminal = only(tasks, "task_result")
        task_spans.append((terminal["started_ns"], terminal["finished_ns"]))
        stream_spans.append((stream["requests"][0]["request_ns"], stream["requests"][-1]["last_frame_ns"]))
        results[workload] = {"stream": stream, "local": local, "hook_associations": hook_join,
                             "endpoint_port": run["model_server_ports"][agent_id - 1],
                             "model_to_tool": bind_tape_tools(tapes[workload], local, private_controls=private_controls),
                             "tcp_during_exchange": bind_tcp_windows(hooks, stream, traces)}
    require(len(set(identities.values())) == len(agents), "agents unexpectedly shared one endpoint process")
    overlap = overlap_ns(task_spans)
    require(overlap > 0, "concurrent agent task lifetimes did not overlap")
    # Separate stream activity ranges can overlap even when individual frame writes are serialized.
    stream_overlap = overlap_ns(stream_spans)
    if len(agents) > 1:
        require(stream_overlap > 0, "independent agents did not overlap while using their recorded endpoints")
    kernel = audit_replay_kernel(traces, agents, identities)
    coverage = lease_coverage(traces)
    return {"name": name, "mode": mode, "cpu": run["cpu"], "codex_version": run["codex_version"], "model": run["model"],
            "loader_sha256": loader, "workloads": results, "kernel": kernel,
            "concurrent_task_overlap_ns": overlap if len(agents) > 1 else None,
            "concurrent_stream_span_overlap_ns": stream_overlap if len(agents) > 1 else None,
            "generic_wake_capture": {
                "complete": coverage["complete"], "omitted_by_event_cap": policy["stats"]["runtime_budget_exhausted"],
                "retained_pairs": policy["stats"]["runtime_wake"], "lease_coverage": coverage,
                "unobserved_enqueue_count": 0 if coverage["complete"] else None,
            },
            "runtime_max_events": only(traces, "attached").get("runtime_max_events", 2048),
            "wake_run_pairs": policy["stats"]["runtime_wake"],
            "preferred_admissions": policy["stats"]["policy_admissions"],
            "ordinary_workers": policy["ordinary_workers"], "worker_cpu_ns": policy["ordinary_worker_cpu_ns"]}


def bind_manifest(manifest, trial, signatures):
    require(manifest.get("loader_sha256") == trial["loader_sha256"] and manifest.get("real_policy") == "refined"
            and manifest.get("cpu") == trial["cpu"] and all(manifest.get("tapes", {}).get(w) == signatures[w] for w in trial["workloads"]),
            "batch and raw evidence disagree on scheduling or tape contents")
    require(integer(manifest.get("server_cpu")) and manifest["server_cpu"] != manifest["cpu"],
            "batch assigns an endpoint to the measured workload CPU")
    if "model" in manifest:
        require(manifest["model"] == trial.get("model"), "batch model and Codex run disagree")
    row = next(r for r in manifest["runs"] if r["name"] == trial["name"])
    servers = row.get("servers")
    require(isinstance(servers, list) and len(servers) == len(trial["workloads"]),
            "batch and trace disagree on endpoint count")
    for recorded, (workload, agent) in zip(servers, trial["workloads"].items()):
        stream = agent["stream"]
        require(recorded.get("workload") == workload and recorded.get("returncode") == 0
                and integer(recorded.get("port"), 1) and recorded["port"] == agent["endpoint_port"]
                and recorded.get("pid") == stream["server_pid"] and recorded.get("start_ticks") == stream["server_start_ticks"]
                and recorded.get("uid") == recorded.get("euid") == manifest["uid"] == stream["server_uid"]
                and recorded.get("cpu_affinity") == stream["cpu_affinity"] == [manifest["server_cpu"]],
                "endpoint process or affinity disagrees with the batch manifest")


def check_acquisition(directory, name, manifest):
    """Cross-check each restricted run's frozen sources against its actual acquisition batch."""
    source_hashes = read_json(directory / name / "source-sha256.json")
    origin = manifest.get("prefix_origins", {}).get(name)
    expected = (origin if origin is not None else manifest)["acquisition_sha256"]
    require(isinstance(expected, dict) and expected and all(source_hashes.get(k) == v for k, v in expected.items()),
            "restricted run source hashes differ from its acquisition batch")
    return "verified_prior_run" if origin is not None else "acquired_here"


def check_origins(directory, manifest):
    is_prior = {r["name"] for r in manifest["runs"] if r.get("origin") == "verified_prior_run"}
    origins = set(manifest.get("prefix_origins", {}))
    require(is_prior == origins, "a reused run lacks matching provenance")
    if origins:
        from resume_replay_trials import verify_origin_files
        from run_replay_trials import BatchFailure

        require(origins == {row[0] for row in RUNS[:3]}, "only the successful intervals prefix may be reused")
        try:
            require(verify_origin_files(directory)["ok"], "incomplete prior-run provenance")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, BatchFailure) as exc:
            raise EvidenceError("copied intervals evidence differs from its original checked manifest") from exc


def verify_batch(directory, reference=None, *, scripted_control=False):
    from replay_fidelity import compare_stream_clocks
    from replay_local_checks import compare_local

    directory = Path(directory)
    source = Path(reference) if reference else directory
    manifest = read_json(directory / "batch.json")
    in_place = source.resolve() == directory.resolve()
    runs = RUNS
    if scripted_control:
        require(in_place and manifest.get("scripted_local_control") is True and manifest.get("external_network") is False
                and manifest.get("network_interfaces") == ["lo"],
                "expected an explicitly labelled local scripted control")
        runs = [(name.replace("record-", "scripted-"), "scripted", workloads) if mode == "record"
                else (name, mode, workloads) for name, mode, workloads in RUNS]
    else:
        require(manifest.get("scripted_local_control", False) is False,
                "a scripted control cannot supply a live recording")
    check_batch_rows(manifest, runs if in_place else [r for r in runs if r[1] == "replay"])
    check_origins(directory, manifest)
    source_manifest = manifest if in_place else read_json(source / "batch.json")
    if not in_place:
        require(source_manifest.get("scripted_local_control", False) is False, "reference recordings are scripted")
        check_batch_rows(source_manifest, RUNS)
        check_origins(source, source_manifest)
    fixtures = ("intervals", "ledger")
    tapes = {w: directory / "tapes" / (w + ".json") for w in fixtures}
    signatures = {w: sha256(path.read_bytes()).hexdigest() for w, path in tapes.items()}
    require(len(set(signatures.values())) == len(fixtures), "independent fixtures have identical tape files")
    for w, signature in signatures.items():
        require(sha256((source / "tapes" / (w + ".json")).read_bytes()).hexdigest() == signature,
                "tape differs from captured live reference")
    recordings, trials, common = {}, [], None
    for name, mode, workloads in runs:
        baseline = mode in ("record", "scripted")
        provenance = source_manifest if baseline else manifest
        authenticated_record = mode == "record" and provenance.get("response_source", "authenticated_model") == "authenticated_model"
        run = verify_run(source if baseline else directory, name, mode, workloads, tapes,
                         authenticated_record=authenticated_record)
        bind_manifest(provenance, run, signatures)
        run["acquisition"] = check_acquisition(source if baseline else directory, name, provenance)
        current = (run["cpu"], run["codex_version"], run["model"], run["loader_sha256"])
        if common is None:
            common = current
        require(current == common, "the workload CPU, CLI, model or scheduler build changed")
        for workload, agent in run["workloads"].items():
            if baseline:
                recordings[workload] = agent
                continue
            original = recordings[workload]
            agent["local_comparison"] = compare_local(original["local"], agent["local"])
            agent["request_clock_comparison"] = compare_stream_clocks(original["stream"], agent["stream"])
        trials.append(run)
    replay_signals = {kind: sum(agent[kind]["classified_wakes"] for run in trials if run["mode"] == "replay"
                                for agent in run["kernel"]["agents"])
                      for kind in ("response_ready", "request_ready")}
    require(all(replay_signals.values()), "replay lacks a kernel readiness signal across the measured runs")
    return {"ok": True, "response_source": "scripted_local_control" if scripted_control else "recorded_live_model",
            "model_upstream": None if scripted_control else source_manifest.get("response_source", "authenticated_model"),
            "replay_kernel_wakes": replay_signals, "tape_sha256": signatures, "runs": trials, "codex_version": common[1],
            "loader_sha256": manifest["loader_sha256"], "workload_cpu": common[0], "model": common[2], "recorded_agents": 0 if scripted_control else len(recordings),
            "scripted_baseline_agents": len(recordings) if scripted_control else 0,
            "replayed_agents": sum(len(run["workloads"]) for run in trials if run["mode"] == "replay"),
            "definitions": {
                "stream_timing": "Server flush completion relative to receipt of each complete HTTP request body.",
                "request_clock_comparison": "Offsets relative to each session's first POST. A negative submission shift denotes an earlier request.",
                "kernel_context": "TCP-readable wake paths and authenticated helper exit paths reconstructed from kernel events. Thread execution can combine several writes or process other work.",
                "concurrent_stream_span_overlap_ns": "Intersection of the two agents' first POST to final frame intervals.",
            }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--scripted-control", action="store_true", help="validate an explicitly labelled offline control")
    source.add_argument("--reference", type=Path, help="original full batch if directory used imported tapes")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = verify_batch(args.directory, args.reference, scripted_control=args.scripted_control)
    except (EvidenceError, OSError, ValueError, KeyError, TypeError, IndexError) as error:
        # Never echo an unexpected request body, decoded response, or raw HTTP exception.
        reason = str(error) if isinstance(error, EvidenceError) else type(error).__name__
        print(json.dumps({"ok": False, "error": reason}), file=sys.stderr)
        return 1
    payload = json.dumps(result, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(payload)
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
