"""Start two selected offline sessions behind a passive kernel observer on EEVDF."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import time

from benchmark_concurrent_evidence import summarize_concurrent
from benchmark_recording_inventory import receipt_identity


ORIGINAL_PROOF = Path(__file__).resolve().parents[1] / "docs/evidence/followup07-initial-concurrent.json"


def selected_pair(ranking):
    if ranking["status"] != "frozen":
        raise ValueError("concurrent replay requires a frozen, validated pool")
    tools, transitions = ranking["tool_intensive"], ranking["transition_intensive"]
    selected = ([tools[0], transitions[0]] if tools and transitions else (tools + transitions)[:2])
    accepted = {r["instance_id"] for r in ranking["candidates"]
                if r["screening"] == "accepted" and r["replay"] == "passed"}
    if len(set(selected)) != 2 or not set(selected) <= accepted:
        raise ValueError("two distinct independently validated recordings are required")
    return selected


def selected_recordings(ranking, candidates):
    """Bind every category and rank to its independently verified recording."""
    if ranking["status"] != "frozen":
        raise ValueError("expected a frozen selection")
    current = {row["instance_id"]: row for row in candidates}
    result = {}
    seen = set()
    for category in ("tool_intensive", "transition_intensive"):
        result[category] = []
        for instance in ranking[category]:
            row = current[instance]
            stamp = receipt_identity(instance, row["record_verification"])
            if (instance in seen or row["screening"] != "accepted" or row["replay"] != "passed" or
                    stamp != receipt_identity(instance, row["replay_verification"])):
                raise ValueError("selected recording lacks matching independent receipts")
            seen.add(instance)
            result[category].append({"instance_id": instance, "recording_sha256": stamp})
    return result


def matches_frozen_pool(proof, ranking, candidates):
    """Check the complete ordered selection and the two observed agent lifetimes' recordings."""
    if not isinstance(proof, dict) or not isinstance(proof.get("agents"), list):
        return False
    try:
        pair = selected_pair(ranking)
        expected = selected_recordings(ranking, candidates)
        if "selected_recordings" in proof:
            if proof["selected_recordings"] != expected:
                return False
        else:
            # The one pair-only receipt with a contemporaneous full-pool witness.
            if len(candidates) != 30:
                return False
            original = json.loads(ORIGINAL_PROOF.read_bytes())
            if proof != original["concurrent"] or original["selected_recordings"] != expected:
                return False
        measured = {row["instance_id"]: row["recording_sha256"] for row in proof["agents"]}
        if len(proof["agents"]) != 2 or set(measured) != set(pair):
            return False
        digests = {row["instance_id"]: row["recording_sha256"] for group in expected.values() for row in group}
        return all(measured[name] == digests[name] for name in pair)
    except (OSError, KeyError, TypeError, ValueError):
        return False


def replace_concurrent_proof(path, proof, write):
    """Keep the previous exact receipt across retries and atomically replace the active one."""
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if path.is_file():
            previous = path.read_bytes()
            digest = hashlib.sha256(previous).hexdigest()
            archive = path.with_name(f"concurrent-verification-prior-{digest}.json")
            try:
                os.link(path, archive)
            except FileExistsError:
                if archive.read_bytes() != previous:
                    raise ValueError("concurrent receipt archive differs")
            os.fsync(directory)
        write(path, proof)
        os.fsync(directory)
    finally:
        os.close(directory)


def _scheduler_sequence():
    sysfs = Path("/sys/kernel/sched_ext")
    if not sysfs.exists():
        return None
    if (sysfs / "state").read_text().strip() != "disabled":
        raise RuntimeError("concurrent replay requires EEVDF")
    return int((sysfs / "enable_seq").read_text())


@contextmanager
def observe(directory, pids, duration):
    # The caller owns the mode-0700 directory; the observer adds only private files.
    command = [sys.executable, "-I", str(Path(__file__).with_name("benchmark_wake_observer.py")),
               "--output-dir", str(directory), "--duration", str(duration)]
    for pid in pids:
        command.extend(("--supervisor-pid", str(pid)))
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, close_fds=True)
    try:
        deadline = time.monotonic() + 30
        while not (directory / "ready.json").is_file():
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("kernel observer failed to become ready")
            time.sleep(0.05)
        yield
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    if process.returncode:
        raise RuntimeError("kernel observer failed to drain")


def _wait_supervisors(inbox, futures):
    deadline = time.monotonic() + 75
    pids = {}
    while len(pids) < len(futures):
        for future in futures:
            if future.done():
                future.result()
                raise RuntimeError("replay worker exited before launch")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("replay workers did not reach the launch gate")
        try:
            index, pid = inbox.get(timeout=min(0.1, remaining))
        except queue.Empty:
            continue
        if index in pids or pid in pids.values() or type(pid) is not int or pid < 2:
            raise RuntimeError("invalid replay supervisor identity")
        pids[index] = pid
    return [pids[i] for i in range(len(futures))]


def run_concurrent(ranking, directory, measure, validate, duration):
    """Run fresh prepared workspaces; return only the aggregate concurrent proof.

    measure(instance, slot, on_supervisor, gate_read_fd) must launch an offline
    worker gated on a single b'1' and return its private session result.
    validate(instance, result) independently grades the completed run, verifies
    it against the recording, and returns input for summarize_concurrent().
    Preparation happens before this call and grading after both clients finish.
    """
    pair = selected_pair(ranking)
    sequence = _scheduler_sequence()
    directory = Path(directory)
    directory.mkdir(mode=0o700, exist_ok=False)
    inbox = queue.Queue()
    with ThreadPoolExecutor(max_workers=2) as workers, ExitStack() as gates:
        futures, writers = [], []
        for slot, instance in enumerate(pair):
            read, write = os.pipe()
            gates.callback(os.close, read)
            gates.callback(os.close, write)
            writers.append(write)
            def ready(pid, index=slot):
                inbox.put((index, pid))
            futures.append(workers.submit(measure, instance, slot, ready, read))
        pids = _wait_supervisors(inbox, futures)
        with observe(directory, pids, duration):
            for write in writers:
                os.write(write, b"1")
            results = [future.result() for future in futures]
    if _scheduler_sequence() != sequence:
        raise RuntimeError("scheduler changed during concurrent validation")
    status = json.loads((directory / "status.json").read_text())
    records = [validate(instance, result) for instance, result in zip(pair, results, strict=True)]
    if [r["instance_id"] for r in records] != pair:
        raise ValueError("validation did not use the selected pair")
    with (directory / "wakes.jsonl").open() as events:
        return summarize_concurrent(records, (json.loads(line) for line in events), status)


def demonstrate(runner, ranking):
    """Repeat two previously validated recordings using an existing PhaseRunner."""
    pair = selected_pair(ranking)
    paths = {instance: runner.prepare(instance) for instance in pair}
    trial = "concurrent-" + str(time.time_ns())
    cpus = {}
    recording_digests = {}
    for instance, job in paths.items():
        client = json.loads((job.task / "record-client.json").read_text())
        with (job.task / "record-relay/journal.jsonl").open() as journal:
            relay = json.loads(next(journal))
        relay_cpu, = relay["cpu_affinity"]
        cpus[instance] = client["cpu"], relay_cpu
        runner.restore(job)

    def measure(instance, slot, ready, gate):
        return runner.session(paths[instance], "replay", cpus[instance], "screening",
                              trial_name=trial, on_supervisor=ready, start_gate_fd=gate)

    def validate(instance, native):
        job = paths[instance]
        if native.get("ok") is not True or runner.grade(job, trial)["status"] != "accepted":
            raise ValueError("concurrent benchmark replay failed acceptance")
        verified = runner.verify(job, replay=True, name=trial)
        if verified["ok"] is not True or verified["replay_outbound_requests"] != 0:
            raise ValueError("concurrent benchmark replay failed independent verification")
        recording_digests[instance] = receipt_identity(instance, verified)
        with (job.task / (trial + "-relay/journal.jsonl")).open() as journal:
            exchanges = [row for row in map(json.loads, journal) if row["type"] == "exchange"]
        first, last = exchanges[0], exchanges[-1]
        hooks_path = job.work / (trial + "-client/hooks.jsonl")
        with hooks_path.open() as hooks:
            record = {"instance_id": instance, "workspace": str(job.workspace), "validated": True,
                      "native": native, "hooks": list(map(json.loads, hooks)),
                      "stream_start_ns": first["request_ns"],
                      "stream_end_ns": last["request_ns"] + last["frames"][-1]["actual_ns"]}
        if native.get("workflow_profile") == "native-tools-v3":
            from benchmark_native_fidelity import executed_tool_groups, model_tool_groups
            from benchmark_tape import read_tape_with_digest

            tape, _ = read_tape_with_digest(job.tape, instance, workflow_profile="native-tools-v3")
            record["tool_groups"] = executed_tool_groups(tape, hooks_path, native)
            record["model_call_ids"] = [[call["call_id_sha256"] for call in group]
                                        for group in model_tool_groups(tape)]
            with hooks_path.with_name("native-tools.jsonl").open() as tools:
                record["native_tools"] = list(map(json.loads, tools))
        return record

    proof = run_concurrent(ranking, runner.root / trial, measure, validate, runner.args.timeout + 30)
    for agent in proof["agents"]:
        agent["recording_sha256"] = recording_digests[agent["instance_id"]]
    return proof
