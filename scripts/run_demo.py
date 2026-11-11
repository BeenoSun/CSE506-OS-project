#!/usr/bin/env python3
"""Bounded privileged integration test. Stops its loader even on workload failure."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def state():
    result = {}
    for name in ("state", "enable_seq", "switch_all", "root/ops"):
        path = Path("/sys/kernel/sched_ext") / name
        result[name] = path.read_text().strip() if path.exists() else None
    return result


def run_mode(out, mode, seconds, cpu):
    prefix = out / mode
    before = state()
    if before["state"] != "disabled":
        raise RuntimeError("A scheduler is already active; refusing to replace it")
    with tempfile.TemporaryDirectory(prefix="scx-agent-") as temp:
        sock = str(Path(temp) / "control.sock")
        loader_cmd = [str(ROOT / "build/scx_agent"), "--socket", sock,
                      "--duration", str(int(seconds) + 20)]
        if mode == "disabled":
            loader_cmd.append("--no-boost")
        workload_cmd = [sys.executable, str(ROOT / "scripts/workload.py"),
                        "--socket", sock, "--seconds", str(seconds)]
        if cpu is not None:
            workload_cmd += ["--cpu", str(cpu)]
        metadata = {"mode": mode, "synthetic": True, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "loader_command": loader_cmd, "workload_command": workload_cmd, "before": before}
        with open(str(prefix) + ".scheduler.jsonl", "w") as log, \
             open(str(prefix) + ".scheduler.stderr", "w") as errors:
            loader = subprocess.Popen(loader_cmd, stdout=log, stderr=errors)
            try:
                deadline = time.monotonic() + 10
                while not Path(sock).exists():
                    if loader.poll() is not None:
                        raise RuntimeError(f"Loader exited {loader.returncode}; see {prefix}.scheduler.stderr")
                    if time.monotonic() > deadline:
                        raise TimeoutError("Loader did not become ready")
                    time.sleep(0.05)
                metadata["active"] = state()
                if metadata["active"]["state"] != "enabled" or metadata["active"]["root/ops"] != "agent_demo":
                    raise RuntimeError("Expected custom scheduler is not active")
                with open(str(prefix) + ".workload.jsonl", "w") as worklog, \
                     open(str(prefix) + ".workload.stderr", "w") as workerrors:
                    subprocess.run(workload_cmd, stdout=worklog, stderr=workerrors,
                                   check=True, timeout=seconds + 15)
                if loader.poll() is not None:
                    raise RuntimeError("Scheduler exited before the workload finished")
            finally:
                if loader.poll() is None:
                    loader.send_signal(signal.SIGINT)
                try:
                    loader.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    loader.kill()
                    loader.wait()
                metadata["loader_returncode"] = loader.returncode
                metadata["after"] = state()
                Path(str(prefix) + ".run.json").write_text(json.dumps(metadata, indent=2) + "\n")
        if loader.returncode or metadata["after"]["state"] != "disabled":
            raise RuntimeError("Scheduler failed or did not detach cleanly")
    verify = [sys.executable, str(ROOT / "scripts/verify_demo.py"), "--scheduler",
              str(prefix) + ".scheduler.jsonl", "--workload", str(prefix) + ".workload.jsonl"]
    if mode == "disabled":
        verify.append("--no-boost")
    result = subprocess.run(verify, capture_output=True, text=True)
    Path(str(prefix) + ".verification.json").write_text(result.stdout)
    print(result.stdout, end="", flush=True)
    if result.returncode:
        raise RuntimeError(result.stderr or "Evidence verification failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new evidence directory (must not exist)")
    parser.add_argument("--seconds", type=float, default=6)
    parser.add_argument("--cpu", type=int)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("run with sudo on the host; BPF load requires privileges")
    if not 2 <= args.seconds <= 60:
        parser.error("--seconds must be between 2 and 60")
    if not (ROOT / "build/scx_agent").is_file():
        parser.error("build/scx_agent missing; run make first")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    status = {"ok": False}
    try:
        result = subprocess.run([sys.executable, str(ROOT / "scripts/preflight.py")],
                                check=True, capture_output=True, text=True)
        (out / "environment.json").write_text(result.stdout)
        inputs = [ROOT / "Makefile", *ROOT.glob("src/*"),
                  *ROOT.glob("scripts/*.py"), *ROOT.glob("tests/*.py")]
        hashes = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in sorted(inputs) if p.is_file()}
        hashes["build/scx_agent"] = hashlib.sha256((ROOT / "build/scx_agent").read_bytes()).hexdigest()
        (out / "source-sha256.json").write_text(json.dumps(hashes, indent=2) + "\n")
        for mode in ("disabled", "enabled"):
            run_mode(out, mode, args.seconds, args.cpu)
        status = {"ok": True, "synthetic": True, "modes": ["disabled", "enabled"]}
    except Exception as exc:
        status["error"] = str(exc)
        print(f"FAIL: {exc}", file=sys.stderr)
    finally:
        (out / "result.json").write_text(json.dumps(status, indent=2) + "\n")
        # Leave readable evidence owned by the invoking user, not root.
        invoking_uid = os.environ.get("SUDO_UID", os.environ.get("PKEXEC_UID"))
        if invoking_uid is not None:
            uid = int(invoking_uid)
            gid = pwd.getpwuid(uid).pw_gid
            for path in [*out.rglob("*"), out]:
                os.chown(path, uid, gid)
    return 0 if status["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
