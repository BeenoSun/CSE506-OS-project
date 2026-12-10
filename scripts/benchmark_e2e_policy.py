"""Follow-up 08 scheduling classes and bounded lifetime of the Follow-up 03 loader."""

from contextlib import ExitStack
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
import time

from run_real_demo import state, watch_target

ROOT = Path(__file__).resolve().parents[1]
FROZEN = "9d2bd66b0773977395d56948ef1464b68d4b0d29"
BUILD = ROOT / "build/followup08-policy"
DEFAULT_LOADER = BUILD / "build/scx_agent"
# The original measured executable and the same source rebuilt on this host.
# DWARF paths, compiler versions and kernel BTF can change a rebuild's bytes.
# Deployment elsewhere requires independent provenance review of a new digest.
LOADER_DIGESTS = {
    "c904cbb0aa06284935e18110ebde3167a9107fb4fc5a8c39d33b3a7185a5810b",
    "abd204e6988a8144f9274603e0b38800aa0178802ecd3cf9203a517e0d87427b",
}
MODES = {"B1": None, "B2": "off", "B3": "refined"}
SENSITIVITY_LOADER = ROOT / "build/scx_agent"
SENSITIVITY_SHA256 = "d41d3242768a4cc816e7cdf56238e3823c249687054c5a5a4cbef4ff1506f700"
MATCHED_LOADER = ROOT / "build/followup11-matched/scx_agent"
MATCHED_SHA256 = "bec27ab3faed2e94dd828cc249b0c277a7469ebabaf8306f7d3aa6d8e94e45a5"
JOINT_LOADER = ROOT / "build/followup12-joint/scx_agent"
JOINT_SHA256 = "6a1c776bd68d63e061498e6028b3b192776d264dd57b4bff0be12e718f90d476"
OVERHEAD_LOADER = ROOT / "build/followup13/scx_agent"
OVERHEAD_SHA256 = "1ff0789f2a760305b8ab048fd34cfffb6dba4951d688a6ab1f8af761e5850392"


@dataclass(frozen=True)
class SchedulerSettings:
    preferences: str
    budget: int
    slice_ms: int

    def arguments(self, mode):
        if (self.preferences not in ("neither", "response", "request", "both")
                or mode != ("off" if self.preferences == "neither" else "refined")
                or type(self.budget) is not int or self.budget not in (1, 4, 8)
                or self.preferences != "both" and self.budget != 4
                or type(self.slice_ms) is not int or self.slice_ms not in (1, 2, 4)):
            raise ValueError("invalid sensitivity configuration")
        return ["--preferences", self.preferences, "--response-budget", str(self.budget),
                "--slice-ms", str(self.slice_ms)]


def build_frozen():
    hashes = json.loads((ROOT / "docs/evidence/followup03/trial-3-refined/source-sha256.json").read_text())
    for name, digest in hashes.items():
        if name != "Makefile" and not name.startswith("src/"):
            continue
        content = subprocess.check_output(["git", "show", FROZEN + ":" + name], cwd=ROOT)
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("Follow-up 03 source hash mismatch")
        path = BUILD / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    subprocess.run(["make", "-s", "-j2"], cwd=BUILD, check=True)
    digest = hashlib.sha256(DEFAULT_LOADER.read_bytes()).hexdigest()
    return {"commit": FROZEN, "executable": str(DEFAULT_LOADER), "sha256": digest,
            "digest_verified_for_timing": digest in LOADER_DIGESTS}


def scheduling_class(policy):
    return os.SCHED_OTHER if MODES[policy] is None else 7


def verify_task(tid, policy, allowed_cpus, *, service=False):
    """Read actual kernel enrollment; sched_getscheduler alone also says 7 after detach."""
    want = os.SCHED_OTHER if service else scheduling_class(policy)
    fields = {}
    for line in Path(f"/proc/{tid}/sched").read_text().splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() in ("ext.enabled", "policy"):
            fields[key.strip()] = int(value.strip())
    observed = os.sched_getscheduler(tid)
    affinity = sorted(os.sched_getaffinity(tid))
    enabled = fields.get("ext.enabled")
    return {"policy": observed, "ext_enabled": enabled, "affinity": affinity,
            "ok": observed == fields.get("policy") == want and enabled == int(want == 7)
            and affinity == sorted(set(allowed_cpus))}


def enroll_current(policy, cpus):
    """Called in the single-threaded workload child before fork/exec or gate release."""
    cpus = set(cpus)
    os.sched_setaffinity(0, cpus)
    os.sched_setscheduler(0, scheduling_class(policy), os.sched_param(0))
    proof = verify_task(os.getpid(), policy, cpus)
    if not proof["ok"]:
        raise RuntimeError("workload scheduling-class enrollment failed")
    return proof


def watch_socket(runtime_socket, pid):
    # The unchanged kernel loader checks SCM_CREDENTIALS: real root direct parent.
    with tempfile.TemporaryDirectory(prefix="cse8-watch-", dir="/tmp") as reply:
        return watch_target(str(runtime_socket), pid, reply)


def publish_hook(row, state_data, runtime_socket):
    """Call under the native guard lock, after its decision and before writing it."""
    import restricted_hook as hooks
    marker = state_data.setdefault("e2e_scheduler", hooks.initial_state())
    event = row["event"]
    marker["models"] = state_data["models"]
    intent = state_data.get("native_intent") or {}
    marker["tool"] = intent.get("key") if event != "Stop" else None
    if event in ("PreModelRequest", "PreToolUse", "Stop"):
        marker["continuation"] = False
    elif event == "PostToolUse" and not marker["tool"]:
        marker["continuation"] = True
    # Intercepted native edits may have no PostToolUse. Never manufacture tool_ok.
    hooks.publish_policy(row, marker, str(runtime_socket))
    guard = row["guard"]
    if guard["reason"] != "invalid_hook_identity" and guard["decision"] != "deny":
        hooks.change_phase(row, marker, str(runtime_socket), classify_wakes=True)
    else:
        row["bridges"] = []


def verify_attachment(row, mode, settings=None, *, matched=False, overhead=False):
    required = dict(type="attached", protocol_version=2, name="agent_demo", partial=True,
                    boosts_enabled=False, wake_paths=True, classify_wakes=True,
                    queue_depths=not overhead, real_policy=mode, slice_ns=2_000_000,
                    lease_ns=50_000_000, cooldown_ns=100_000_000)
    if mode == "refined":
        required.update(policy_response_budget=4, policy_request_budget=None, policy_expiry_ns=1_000_000_000)
    elif mode == "off":
        required.update(policy_admission_limit=0)
    if settings is not None:
        settings.arguments(mode)
        required.update(slice_ns=settings.slice_ms * 1_000_000,
                        prefer_response=settings.preferences in ("response", "both"),
                        prefer_request=settings.preferences in ("request", "both"))
        if mode == "refined":
            required["policy_response_budget"] = settings.budget
    if matched:
        required["classify_after_observation_limit"] = True
    if overhead:
        required.update(overhead_profile=True, prefer_response=True, prefer_request=True)
    if not required.keys() <= row.keys() or any(row[key] != value for key, value in required.items()):
        raise RuntimeError("unexpected Follow-up 03 loader configuration")


def summarize_loader(stream, mode, *, overhead=False):
    """Only aggregate kernel counters leave the private per-event log."""
    result = {"observations_per_window": 2048}
    for line in stream:
        row = json.loads(line)
        kind = row["type"]
        if kind == "stats":
            result["final_stats"] = row["stats"]
        elif kind in ("detached", "policy_accounting", "wake_classifier_summary"):
            result[kind] = row
        elif kind == "queue_depths":
            result[kind] = {key: row[key] for key in ("samples", "both_nonempty", "read_errors", "max", "timing")}
        elif kind == "overhead_snapshot" and overhead:
            result.setdefault("overhead_snapshots", []).append(row)
    receipt = result.get("policy_accounting", {})
    stats = result.get("final_stats", {})
    admissions = receipt.get("policy_admissions")
    if not (result.get("detached", {}).get("normal") is True and receipt.get("complete") is True
            and receipt.get("enqueues") == receipt.get("accounted_enqueues") == stats.get("enqueue")
            and type(admissions) is int and admissions == receipt.get("traced_admissions") == stats.get("policy_admissions")
            and (mode != "off" or admissions == 0) and ("queue_depths" in result) == (not overhead)):
        raise RuntimeError("incomplete scheduler accounting or invalid admissions")
    return result


def sealed_loader(path, *, sensitivity=False, matched=False, joint=False, overhead=False):
    # Pinned bytes are copied before file use, including when the build tree is user-owned.
    with Path(path).open("rb") as source:
        content = source.read(8 * 1024 * 1024 + 1)
    digest = hashlib.sha256(content).hexdigest()
    expected = {MATCHED_SHA256 if matched else SENSITIVITY_SHA256} if sensitivity else LOADER_DIGESTS
    if joint:
        expected = {JOINT_SHA256}
    if overhead:
        expected = {OVERHEAD_SHA256}
    if digest not in expected:
        raise ValueError("unrecognized scheduler loader digest")
    fd = os.memfd_create("followup03-scx-agent", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        with os.fdopen(os.dup(fd), "wb") as writer:
            writer.write(content)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW |
                    fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        return fd, digest
    except BaseException:
        os.close(fd)
        raise


class SchedulerArm:
    def __init__(self, policy, directory, uid, duration, service_cpu, *, loader=None, settings=None, matched=False,
                 joint=False, overhead=False):
        self.policy = policy
        self.mode = MODES[policy]
        if not 1 <= duration <= 3600 or not 0 < uid < 2**32-1 or service_cpu < 0:
            raise ValueError("invalid scheduler trial bounds")
        self.uid, self.duration, self.service_cpu = uid, int(duration), service_cpu
        self.directory = Path(directory)
        self.settings = settings
        self.matched = matched
        self.joint = joint
        self.overhead = overhead
        if overhead and (policy != "B3" or settings is not None or matched or joint):
            raise ValueError("overhead profiling requires the frozen B3 defaults")
        if joint and (policy != "B3" or settings is not None or matched):
            raise ValueError("joint queue measurement requires the frozen B3 defaults")
        if matched and settings is None:
            raise ValueError("matched observation requires a sensitivity configuration")
        self.extra_arguments = settings.arguments(self.mode) if settings is not None else []
        experiment_loader = MATCHED_LOADER if matched else SENSITIVITY_LOADER
        self.loader = Path(loader or (experiment_loader if settings is not None else DEFAULT_LOADER))
        if joint:
            self.loader = JOINT_LOADER
        if overhead:
            self.loader = OVERHEAD_LOADER
            self.extra_arguments = SchedulerSettings("both", 4, 2).arguments(self.mode)
        self.process = self.runtime_socket = None
        self.resources = ExitStack()
        self.evidence = {"policy": policy, "design_hooks_enabled": self.mode is not None,
                         "source_commit": FROZEN if self.mode is not None and settings is None else None}
        if settings is not None:
            self.evidence["base_source_commit"] = FROZEN

    def __enter__(self):
        before = state()
        self.evidence["before"] = before
        if before["state"] != "disabled" or before["root/ops"] is not None:
            raise RuntimeError("another sched_ext scheduler is active")
        self.generation = int(before["enable_seq"])
        if self.mode is None:
            self.evidence["active"] = before
            return self
        try:
            self._attach()
            return self
        except BaseException:
            self._finish(require_normal=False)
            raise

    def _attach(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        self.log = self.directory / "scheduler.jsonl"
        def create_private(path, flags):
            return os.open(path, flags | os.O_NOFOLLOW, 0o600)
        log = self.resources.enter_context(open(self.log, "xb", opener=create_private))
        err = self.resources.enter_context(open(self.directory / "scheduler.stderr", "xb", opener=create_private))
        prefix = "cse13-scx-" if self.overhead else "cse8-scx-"
        temp = Path(self.resources.enter_context(tempfile.TemporaryDirectory(prefix=prefix, dir="/tmp")))
        temp.chmod(0o711)  # runtime clients traverse it; only root creates or replaces sockets.
        self.runtime_socket = str(temp / "runtime.sock")
        fd, digest = sealed_loader(self.loader, sensitivity=self.settings is not None, matched=self.matched,
                                   joint=self.joint, overhead=self.overhead)
        self.evidence["loader_sha256"] = digest
        args = ["/usr/bin/setpriv", "--pdeathsig", "TERM", "--",
                "/usr/bin/taskset", "-c", str(self.service_cpu), f"/proc/self/fd/{fd}",
                "--socket", str(temp / "control.sock"), "--runtime-socket", self.runtime_socket,
                "--runtime-uid", str(self.uid), "--duration", str(self.duration),
                "--no-boost", "--real-policy", self.mode, *([] if self.overhead else ["--queue-depths"]),
                *self.extra_arguments]
        try:
            self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=err,
                                            pass_fds=(fd,), close_fds=True)
        finally:
            os.close(fd)
        until = time.monotonic() + 12
        while time.monotonic() < until:
            if self.process.poll() is not None:
                raise RuntimeError("scheduler exited during attachment")
            if Path(self.runtime_socket).is_socket():
                with self.log.open() as stream:
                    first = stream.readline()
                if first.endswith("\n"):
                    header = json.loads(first)
                    verify_attachment(header, self.mode, self.settings, matched=self.matched, overhead=self.overhead)
                    if self.joint and header.get("joint_overflow_bin") != 16:
                        raise RuntimeError("joint queue sampler is missing or uses different bins")
                    self.evidence["attached"] = header
                    self.evidence["active"] = self.check()
                    proof = verify_task(self.process.pid, self.policy, [self.service_cpu], service=True)
                    if not proof["ok"]:
                        raise RuntimeError("scheduler service enrollment failed")
                    self.evidence["loader_placement"] = proof
                    return
            time.sleep(0.025)
        raise TimeoutError("scheduler attachment exceeded 12 seconds")

    def check(self):
        current = state()
        if self.mode is None:
            valid = (current["state"] == "disabled" and current["root/ops"] is None and
                     int(current["enable_seq"]) == self.generation)
        else:
            valid = (self.process is not None and self.process.poll() is None and
                     current["state"] == "enabled" and current["switch_all"] == "0" and
                     current["root/ops"] == "agent_demo" and int(current["enable_seq"]) == self.generation + 1)
        if not valid:
            raise RuntimeError("trial scheduler state or generation changed")
        return current

    def watch(self, pid):
        if self.mode is not None:
            return watch_socket(self.runtime_socket, pid)
        return None

    def _finish(self, *, require_normal):
        try:
            if self.process is not None:
                if self.process.poll() is None:
                    self.process.send_signal(signal.SIGINT)
                try:
                    self.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3)
                self.evidence["loader_returncode"] = self.process.returncode
            after = state()
            self.evidence["after"] = after
            clean = (after["state"] == "disabled" and after["root/ops"] is None)
            self.evidence["cleanup_ok"] = clean
            if not clean:
                raise RuntimeError("scheduler cleanup failed")
            if require_normal and self.mode is not None:
                if self.process.returncode != 0 or int(after["enable_seq"]) != self.generation + 1:
                    raise RuntimeError("loader exited abnormally")
                with self.log.open() as stream:
                    self.evidence.update(summarize_loader(stream, self.mode, overhead=self.overhead))
            if require_normal and self.mode is None and int(after["enable_seq"]) != self.generation:
                raise RuntimeError("baseline scheduler generation changed")
        finally:
            self.resources.close()

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.check()
        finally:
            self._finish(require_normal=exc_type is None)


_WORKER = """
import json, os, signal, sys, time
cpus = {int(cpu) for cpu in sys.argv[1].split(",")}
cls, seconds, worker_index, worker_count, period_ms, busy_ms = map(int, sys.argv[2:])
if os.geteuid() == 0 or os.getuid() == 0:
    sys.exit(2)
os.sched_setaffinity(0, cpus)
os.sched_setscheduler(0, cls, os.sched_param(0))
stopping = False
def finish(*args):
    global stopping
    stopping = True
signal.signal(signal.SIGTERM, finish)
started = time.monotonic_ns()
cpu_start = time.process_time_ns()
deadline = started + seconds * 1_000_000_000
ready = {"pid": os.getpid(), "uid": os.getuid(), "affinity": sorted(os.sched_getaffinity(0)),
         "policy": os.sched_getscheduler(0), "started_ns": started, "role": "ordinary_cpu_competitor",
         "worker_index": worker_index, "worker_count": worker_count,
         "load_mode": "periodic" if period_ms else "continuous",
         "target_duty_fraction": busy_ms / period_ms if period_ms else 1.0}
if period_ms:
    ready.update(period_ms=period_ms, busy_ms=busy_ms, phase_clock="CLOCK_MONOTONIC", phase_origin_ns=0)
print(json.dumps(ready), flush=True)
iterations = 0
periods_worked = 0
if period_ms:
    period_ns, busy_ns = period_ms * 1_000_000, busy_ms * 1_000_000
    first_busy_ns = last_busy_ns = None
    while not stopping and (now := time.monotonic_ns()) < deadline:
        offset = now % period_ns
        if offset < busy_ns:
            cutoff = min(deadline, now - offset + busy_ns)
            first_iteration = iterations
            while not stopping and time.monotonic_ns() < cutoff:
                sum(range(4096))
                iterations += 1
            if iterations > first_iteration:
                periods_worked += 1
                if first_busy_ns is None:
                    first_busy_ns = now
                last_busy_ns = now
        else:
            # Absolute phase shared by every worker. Missed windows do not create catch-up work.
            wake = min(deadline, now - offset + period_ns)
            time.sleep(max(0, wake - time.monotonic_ns()) / 1_000_000_000)
else:
    while not stopping and time.monotonic_ns() < deadline:
        sum(range(4096))
        iterations += 1
finished = time.monotonic_ns()
wall_ns = finished - started
cpu_ns = time.process_time_ns() - cpu_start
result = {"iterations": iterations, "cpu_ns": cpu_ns, "wall_ns": wall_ns,
          "cpu_fraction": cpu_ns / wall_ns, "finished_ns": finished, "stopped_by_driver": stopping}
if period_ms:
    def scheduled_time(ts):
        period, offset = divmod(ts, period_ns)
        return period * busy_ns + min(offset, busy_ns)
    result.update(busy_windows_worked=periods_worked, first_busy_ns=first_busy_ns, last_busy_ns=last_busy_ns,
                  scheduled_busy_wall_ns=scheduled_time(finished) - scheduled_time(started))
print(json.dumps(result), flush=True)
"""


def validate_worker_profile(profile):
    """None selects the original continuous loop. Durations are integer wall milliseconds."""
    if profile is None:
        return None
    if not isinstance(profile, dict) or set(profile) != {"period_ms", "busy_ms"}:
        raise ValueError("periodic worker profile requires period_ms and busy_ms")
    period, busy = profile["period_ms"], profile["busy_ms"]
    if type(period) is not int or type(busy) is not int or not 0 < busy < period <= 1000:
        raise ValueError("expected 0 < busy_ms < period_ms <= 1000")
    return {"period_ms": period, "busy_ms": busy}


class BackgroundWorkers:
    """Ordinary, bounded CPU load with the same topology and work in every policy arm."""

    def __init__(self, policy, cpus, count, uid, gid, duration, *, worker_profile=None):
        self.policy, self.cpus, self.count = policy, sorted(set(cpus)), count
        self.uid, self.gid, self.duration = uid, gid, int(duration)
        self.worker_profile = validate_worker_profile(worker_profile)
        if not self.cpus or not 0 <= count <= 64 or uid <= 0 or gid < 0 or not 1 <= duration <= 3600:
            raise ValueError("invalid CPU worker settings")
        self.processes, self.pids, self.evidence = [], [], []

    def __enter__(self):
        try:
            profile = self.worker_profile or {"period_ms": 0, "busy_ms": 0}
            for index in range(self.count):
                identity = {"user": self.uid, "group": self.gid, "extra_groups": []} if os.geteuid() == 0 else {}
                if not identity and (os.getuid(), os.getgid()) != (self.uid, self.gid):
                    raise PermissionError("worker identity differs")
                proc = subprocess.Popen(["/usr/bin/setpriv", "--pdeathsig", "TERM", "--",
                                         sys.executable, "-I", "-c", _WORKER, ",".join(map(str, self.cpus)),
                                         str(scheduling_class(self.policy)), str(self.duration), str(index),
                                         str(self.count), str(profile["period_ms"]), str(profile["busy_ms"])],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, start_new_session=True, text=True,
                                        cwd="/", env={"PATH": os.defpath, "LANG": "C"}, **identity)
                self.processes.append(proc)
                self.pids.append(proc.pid)
                with selectors.DefaultSelector() as select:
                    select.register(proc.stdout, selectors.EVENT_READ)
                    if not select.select(timeout=5):
                        raise RuntimeError("CPU worker readiness timeout")
                    row = json.loads(proc.stdout.readline())
                row["enrollment"] = verify_task(proc.pid, self.policy, self.cpus)
                if row["pid"] != proc.pid or row["uid"] != self.uid or not row["enrollment"]["ok"]:
                    raise RuntimeError("CPU worker enrollment failed")
                if (row["worker_index"] != index or row["worker_count"] != self.count or
                        (self.worker_profile and (row.get("period_ms"), row.get("busy_ms")) !=
                         (profile["period_ms"], profile["busy_ms"]))):
                    raise RuntimeError("CPU worker load profile mismatch")
                self.evidence.append(row)
            return self
        except BaseException:
            self._stop(validate=False)
            raise

    def _stop(self, validate):
        for proc in self.processes:
            if proc.poll() is None:
                proc.terminate()
        errors = False
        for i, proc in enumerate(self.processes):
            try:
                output, _ = proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                output, _ = proc.communicate(timeout=3)
                errors = True
            if validate:
                try:
                    report = json.loads(output)
                    self.evidence[i].update(report)
                    errors |= (proc.returncode != 0 or report["cpu_ns"] <= 0 or report["iterations"] <= 0
                               or report["stopped_by_driver"] is not True)
                    if self.worker_profile:
                        errors |= (report["busy_windows_worked"] <= 0 or report["scheduled_busy_wall_ns"] <= 0)
                except (ValueError, KeyError, IndexError, TypeError):
                    errors = True
        if validate and errors:
            raise RuntimeError("CPU worker failed or stopped before trial completion")

    def __exit__(self, exc_type, exc, tb):
        self._stop(validate=exc_type is None)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Rebuild the archived Follow-up 03 scheduler")
    parser.add_argument("--build-frozen", action="store_true", required=True)
    parser.parse_args()
    result = build_frozen()
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["digest_verified_for_timing"] else 1)
