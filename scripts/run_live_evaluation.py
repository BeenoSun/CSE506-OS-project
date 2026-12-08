#!/usr/bin/python3
"""Run the preassigned Follow-up 10 native pilot, paired trials and independent grading."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from benchmark_budget import BenchmarkBudget
from benchmark_e2e_native import cleanup_workspace, run_trial
from benchmark_e2e_policy import DEFAULT_LOADER, LOADER_DIGESTS
from benchmark_grader import candidate_row
from benchmark_live_audit import receipt_digest
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE
from followup09.campaign import HEAVY_SHA256, load_sources
from followup09.run import handoff_account
from run_benchmark_cohort import CODEX, SPOOL, PhaseRunner, directory, read, write
from run_benchmark_e2e import CODEX_SHA256, OUTPUT as EARLIER, digest, topology

OUTPUT = Path("/var/lib/cse506-followup10")
REQUESTS, TIMEOUT = 48, 360
BASELINE_SHA256 = "eacab2f5db423dd09e9b499a4d70cba9c0437c0b11ee48658d06a4f19aa6dedf"


def original_receipt(path):
    receipt = read(path)
    if receipt_digest(receipt) != BASELINE_SHA256:
        raise ValueError("original completed Follow-up 10 receipt differs")
    return receipt


def design(*, high=False):
    earlier, heavy = load_sources()
    roster = earlier["design"]["compositions"]["mixed"]
    schedule = []
    for block in range(1, 11):
        # Interleave load across the day and counterbalance the two policy orders within each load.
        loads = ("high",) if high else (("low", "moderate") if block % 2 else ("moderate", "low"))
        for load in loads:
            order = ("B1", "B3") if (block % 2 == 1) == (load != "moderate") else ("B3", "B1")
            for policy in order:
                schedule.append(dict(id=f"live-{load}-{block:02d}-{policy.lower()}", block=block,
                                     load=load, policy=policy, agents=len(roster)))
    spec = dict(roster=roster, host=earlier["host"], schedule=schedule, timeout_s=TIMEOUT,
                requests_per_agent=REQUESTS, max_output_tokens=16384, model="gpt-6.2-sol",
                effort="medium", mode="standard", service_tier="default", target_usd=40, ceiling_usd=60)
    if high:
        original = original_receipt(SCRIPTS.parent / "docs/evidence/followup10/status.json")
        spec.update(phase="high", original_status_sha256=BASELINE_SHA256, opening_budget=original["budget"],
                    high_source_sha256=HEAVY_SHA256, high_setting=heavy["freeze"]["high"],
                    pressure_criteria=heavy["freeze"]["criteria"])
    return spec


def assignments(spec):
    if spec.get("phase") == "high":
        return spec["schedule"]
    return [dict(id="live-pilot", block=0, load="low", policy="B3", agents=1), *spec["schedule"]]


class LiveRunner(PhaseRunner):
    live = True

    def publish(self):
        pass  # The controller owns the public status and the private raw results.

    def collect(self, slot, name, private):
        row, paths = slot.receipt, slot.paths
        row.update(started_ns=None, finished_ns=None, ok=False, execution_completed=False,
                   timed_out=None, grade="unavailable", requests=[])
        if slot.child:
            row.update(started_ns=slot.child.started_ns, finished_ns=slot.child.finished_ns)
        if slot.active is not None and slot.active.is_dir():
            slot.active.rename(paths.work / (name + "-client"))
        result = slot.result or {}
        write(private / (paths.instance + "-client.json"), result)
        row.update({k: result[k] for k in ("tool_cpu_ns", "tool_calls", "model_requests", "timed_out",
                   "turn_completed", "returncode", "policy", "affinity", "reason", "observation_diagnostic") if k in result})
        if slot.child and row["started_ns"] is not None and result:
            row["lifetime_verified"] = ((result.get("pid"), result.get("started_ns"), result.get("finished_ns"))
                                        == (slot.child.proc.pid, row["started_ns"], row["finished_ns"]))
        row["execution_completed"] = (result.get("turn_completed") is True and result.get("returncode") == 0
                                      and result.get("timed_out") is False)
        row["ok"] = result.get("ok") is True and row.get("lifetime_verified") is True
        path = paths.task / (name + "-relay/journal.jsonl")
        if path.is_file():
            journal = [json.loads(line) for line in path.read_bytes().splitlines()]
            row["requests"] = [x for x in journal if x["type"] == "request"]
            row["relay_errors"] = [x["reason"] for x in journal if x["type"] == "divergence"]
        if slot.inode is not None:
            # Preserve exactly this checkout for unpaid grading. No grader overlaps a timed trial.
            saved = paths.work / (name + "-checkout")
            if saved.exists() or saved.is_symlink():
                raise ValueError("previous live checkout archive exists")
            paths.workspace.rename(saved)
            row["checkout_inode"] = list(slot.inode)
            row["grade"] = "pending"
            slot.inode = None

    def grade_saved(self, entry, *, expected_patch=None):
        tag, agent = entry
        paths = self.prepare(agent["instance_id"])
        name = "e2e-" + tag
        saved = replace(paths, workspace=paths.work / (name + "-checkout"))
        receipt_path = paths.work / (name + "-grade/result.json")
        try:
            inode = tuple(agent["checkout_inode"])
            exists = saved.workspace.exists() or saved.workspace.is_symlink()
            if exists:
                info = saved.workspace.lstat()
                if (info.st_dev, info.st_ino) != inode or saved.workspace.is_symlink():
                    raise ValueError("saved workspace identity changed")
            elif not receipt_path.is_file():
                raise ValueError("missing saved workspace and independent grade")
            grade = self.grade(saved, name)
            if grade.get("base_commit") != self.args.commits[agent["instance_id"]]:
                raise ValueError("independent grade base commit differs")
            if expected_patch is not None and grade.get("patch_sha256") != expected_patch:
                raise ValueError("serial grader received a different patch")
            return {"grade": grade["status"], "grade_reason": grade.get("grade_reason"),
                    "grade_receipt": {k: grade[k] for k in ("official_run_id", "patch_sha256",
                                      "patch_bytes", "tests", "image_manifest", "grader_commit") if k in grade},
                    "workspace_cleaned": not exists or cleanup_workspace(saved, inode, self.account)}
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
            return {"grade": "grader_error"}


def recover_grades(runner, attempts, private, publish):
    """Give every infrastructure error one serial local regrade of the identical archived patch."""
    from followup09.archive import open_source
    for item, result in attempts:
        tag = item["id"]
        for agent in result["agents"]:
            if agent.get("grade") != "grader_error" or agent.get("serial_grade_recovery"):
                continue
            paths = runner.prepare(agent["instance_id"])
            pattern = "e2e-" + tag + "-grade-failed-*/result.json"
            archives = sorted(paths.work.glob(pattern))
            if not archives:
                continue
            with open_source(archives[-1], runner.account.pw_uid, 512 * 1024) as stream:
                previous = json.load(stream)
            if (previous.get("status") != "grader_error" or previous.get("instance_id") != paths.instance
                    or previous.get("base_commit") != runner.args.commits[paths.instance]
                    or not isinstance(previous.get("patch_sha256"), str)):
                continue
            digest_before = previous["patch_sha256"]
            finished = runner.grade_saved((tag, agent), expected_patch=digest_before)
            agent.update(finished, serial_grade_recovery={"first_status": "grader_error",
                         "original_patch_sha256": digest_before, "status": finished["grade"]})
            write(private / (tag + ".json"), result)
            publish("grading")


def pilot_passed(result):
    agent, = result["agents"]
    receipts = [r for r in agent["requests"] if r.get("delivered") and "amounts" in r]
    return (bool(receipts) and all(r["settings"]["model"] == "gpt-6.2-sol" and
            r["settings"]["reasoning"].get("effort") == "medium" and r["settings"]["reasoning"]["mode"] == "standard"
            and r["returned_tier"] == "default" and r["reasoning_echo"] == {"mode": "standard", "effort": "medium"}
            for r in receipts) and not result.get("infrastructure_error") and agent.get("lifetime_verified") is True)


def run(uid, *, grades_only=False, high=False):
    from benchmark_live_results import trial_summary

    account = handoff_account(uid)
    spec = design(high=high)
    host = topology()
    if host != spec["host"] or digest(CODEX) != CODEX_SHA256 or digest(DEFAULT_LOADER) not in LOADER_DIGESTS:
        raise ValueError("frozen host, Codex or scheduler binary differs")
    os.umask(0o077)
    spool = directory(OUTPUT, 0, 0, 0o711)
    top = directory(spool / "high", 0, 0, 0o711) if high else spool
    private = directory(top / "private", 0, 0, 0o700)
    with ExitStack() as scope:
        for path in (spool / "private/campaign.lock", EARLIER / "private/campaign.lock", SPOOL / "batch.lock"):
            lock = scope.enter_context(path.open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not high and (spool / "high/private/design.json").exists():
            original_receipt(spool / "status.json")
            return 0  # The original completed snapshot is immutable once the extension opens.
        original = original_receipt(spool / "status.json") if high else None
        if Path("/sys/kernel/sched_ext/state").read_text().strip() != "disabled":
            raise ValueError("another kernel scheduler is active")
        os.sched_setaffinity(0, host["service_cpus"])
        roster = spec["roster"]
        grader = Path(account.pw_dir) / ".cache/cse506-followup07/grader"
        args = SimpleNamespace(profile=NATIVE_PROFILE, protocol=STABLE_HOME_PROFILE, prepare_state=None,
                               commits={i: candidate_row(i)[1]["base_commit"] for i in roster},
                               timeout=TIMEOUT, max_requests=REQUESTS, grader_python=grader / "venv/bin/python",
                               harness_source=grader / "harness")
        schedule = assignments(spec)
        if grades_only:
            prior = read(top / "status.json")
            if prior["state"] not in ("completed", "grading") or len(prior["attempts"]) != len(schedule):
                raise ValueError("grade recovery requires the closed native measurement schedule")
        needs_native = not grades_only and any(not (private / (item["id"] + ".json")).exists()
                                               and not (private / (item["id"] + "-intent.json")).exists() for item in schedule)
        runner = LiveRunner(args, account, spool, stage_tools=needs_native)
        money = BenchmarkBudget(runner.ledger, live=True)
        for instance in roster:
            paths = runner.prepare(instance)
            if not all((paths.state / f).exists() for f in ("base.git", "prompt.txt", "dataset.json")):
                raise ValueError("frozen local benchmark inputs missing")
        assignment = private / "design.json"
        frozen = dict(spec, commits=args.commits, codex_sha256=CODEX_SHA256, loader_sha256=digest(DEFAULT_LOADER))
        if high and any(frozen[key] != original["design"][key] for key in ("commits", "codex_sha256", "loader_sha256")):
            raise ValueError("high-contention runtime or source commits differ from the original live measurement")
        if assignment.exists() and read(assignment) != frozen:
            raise ValueError("design changed during acquisition")
        if high and not any(private.glob("*-intent.json")) and money.summary() != spec["opening_budget"]:
            raise ValueError("shared ledger differs from the fixed opening balance")
        if not assignment.exists():
            write(assignment, frozen)
        attempts = []

        def publish(state):
            status = dict(state=state, design=frozen, budget=money.summary(),
                          attempts=[trial_summary(item, receipt) for item, receipt in attempts])
            write(top / "status.json", status)
            (top / "status.json").chmod(0o444)
            print(json.dumps(dict(state=state, attempts=len(attempts),
                                  reservations=status["budget"]["reserved_attempts"],
                                  upper_usd=status["budget"]["upper_cost_nanousd"] / 1e9)), flush=True)

        stop = None
        for item in schedule:
            tag = item["id"]
            destination = private / tag
            raw = private / (tag + ".json")
            intent = private / (tag + "-intent.json")
            ids = roster[:item["agents"]]
            already_measured = raw.exists()
            if already_measured:
                result = read(raw)
            elif grades_only:
                raise ValueError("missing native receipt for grade-only recovery")
            elif intent.exists():
                # A prior process may have made paid calls. Preserve its evidence and never repeat the assignment.
                result = {"infrastructure_error": True, "reason": "interrupted_assignment",
                          "agents": [{"instance_id": i, "grade": "unavailable", "requests": []} for i in ids]}
                for agent in result["agents"]:
                    paths = runner.prepare(agent["instance_id"])
                    journal = paths.task / ("e2e-" + tag + "-relay") / "journal.jsonl"
                    if journal.is_file():
                        agent["requests"] = [row for line in journal.read_bytes().splitlines()
                                             if (row := json.loads(line)).get("type") == "request"]
                if high:
                    result.update(budget_before=read(intent)["budget_before"], budget_after=money.summary())
                write(raw, result)
            else:
                write(intent, dict(item, budget_before=money.summary()) if high else item)
                publish("running_" + tag)
                try:
                    moderate = item["load"] == "moderate"
                    result = run_trial(runner, ids, trial_id=tag, policy=item["policy"],
                                       workload_cpus=host["workload_cpus"], service_cpus=host["service_cpus"],
                                       workers=spec["high_setting"]["workers"] if high else (4 if moderate else 0),
                                       worker_profile={"period_ms": 40, "busy_ms": 10} if moderate else None,
                                       directory=destination)
                except Exception as exc:
                    (private / (tag + "-error.log")).write_text(traceback.format_exc())
                    result = {"infrastructure_error": True, "reason": "controller_" + type(exc).__name__,
                              "agents": [{"instance_id": i, "grade": "unavailable", "requests": []} for i in ids]}
                if high:
                    result.update(budget_before=read(intent)["budget_before"], budget_after=money.summary())
                write(raw, result)
            attempts.append((item, result))
            if not grades_only and not already_measured:
                publish("measured_" + tag)
            if item["block"] == 0 and not pilot_passed(result):
                stop = "pilot_blocked"
                break
            if any("benchmark_phase_budget_exhausted" in a.get("relay_errors", [])
                   for a in result["agents"]):
                stop = "budget_exhausted"
                break
            if result.get("policy_evidence", {}).get("cleanup_ok") is False:
                stop = "scheduler_cleanup_failed"
                break
        publish("grading")
        entries = [(item["id"], a) for item, result in attempts for a in result["agents"]
                   if a.get("grade") == "pending"]
        if entries:
            # Group by instance so two official jobs never contend for the same image tag or instance container.
            from threading import Lock
            save_lock = Lock()
            def grade_all(instance):
                for tag, agent in entries:
                    if agent["instance_id"] != instance:
                        continue
                    finished = runner.grade_saved((tag, agent))
                    with save_lock:
                        agent.update(finished)
                        item, result = next(x for x in attempts if x[0]["id"] == tag)
                        write(private / (tag + ".json"), result)
                        publish("grading")
            with ThreadPoolExecutor(max_workers=len(roster)) as pool:
                list(pool.map(grade_all, roster))
        recover_grades(runner, attempts, private, publish)
        publish(stop or "completed")
        from benchmark_live_audit import export
        export(top)
        return int(stop is not None)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--run", action="store_true")
    action.add_argument("--finish-grades", action="store_true", help="finish unpaid grading on the closed measurement schedule")
    action.add_argument("--summarize", action="store_true", help="export grouped distributions from fixed local receipts")
    p.add_argument("--high", action="store_true", help="use the high-contention extension and the original cumulative ledger")
    p.add_argument("--uid", type=int, default=1000)
    opts = p.parse_args()
    if opts.plan:
        print(json.dumps(design(high=opts.high), indent=2))
    elif opts.summarize:
        handoff_account(opts.uid)
        from benchmark_live_audit import export
        with (OUTPUT / "private/campaign.lock").open("r") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            print(json.dumps({"trials_reconstructed": export(OUTPUT / "high" if opts.high else OUTPUT)}))
    else:
        raise SystemExit(run(opts.uid, grades_only=opts.finish_grades, high=opts.high))
