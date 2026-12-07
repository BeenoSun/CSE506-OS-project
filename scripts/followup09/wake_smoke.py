"""Bounded preflight for the optional passive observer using five ordinary, gated local fixtures."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import tempfile

from followup09.wake_trace import WakeTrace


# Epoll on a loopback TCP socket and on an exiting child's pipe produce the two
# recorded stack shapes. No benchmark workspace, tape or hosted endpoint is used.
FIXTURE = """
import os, selectors, socket, threading, time
assert os.getuid() != 0 and os.read(0, 1) == b'G'
with socket.create_server(('127.0.0.1', 0)) as listener, socket.create_connection(listener.getsockname()) as client, listener.accept()[0] as server, selectors.EpollSelector() as poll:
    poll.register(client, selectors.EVENT_READ)
    def transmit():
        for _ in range(5):
            time.sleep(.025)
            server.sendall(b'x')
            assert server.recv(1) == b'y'
    writer = threading.Thread(target=transmit)
    writer.start()
    for _ in range(5):
        assert poll.select(2) and client.recv(1) == b'x'
        client.sendall(b'y')
    writer.join()
for _ in range(5):
    rd, wr = os.pipe()
    with selectors.EpollSelector() as poll:
        poll.register(rd, selectors.EVENT_READ)
        child = os.fork()
        if child == 0:
            os.close(rd)
            time.sleep(.025)
            os._exit(0)
        os.close(wr)
        assert poll.select(2) and not os.read(rd, 1)
        os.close(rd)
        assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
"""


def smoke(private_dir, workload_uid, service_cpu):
    """Create a fresh root-owned sibling directory on every attempt; retain private troubleshooting logs."""
    if os.geteuid() != 0 or type(workload_uid) is not int or workload_uid < 1000:
        raise ValueError("invalid_passive_smoke_uid")
    parent = Path(private_dir)
    info = parent.stat()
    if info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError("invalid_passive_smoke_parent")
    private = Path(tempfile.mkdtemp(prefix="wake-smoke-", dir=parent))
    group = pwd.getpwuid(workload_uid).pw_gid
    children = []
    def cleanup(p):
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        p.stdin.close()
    with ExitStack() as resources:
        for _ in range(5):
            child = subprocess.Popen(["/usr/bin/python3", "-I", "-c", FIXTURE], cwd="/", env={"PATH": "/usr/bin:/bin"},
                                     user=workload_uid, group=group, extra_groups=(), stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            resources.callback(cleanup, child)
            children.append(child)
        with WakeTrace(private, [p.pid for p in children], service_cpu=service_cpu) as observer:
            if observer.report.get("reason") != "passive_collecting":
                return {"ok": False, "reason": observer.report["reason"]}
            for p in children:
                p.stdin.write(b"G")
                p.stdin.flush()
            if any(p.wait(timeout=5) for p in children):
                raise ValueError("passive_smoke_fixture_failed")
    if not observer.report["ok"]:
        return observer.report
    rows = [json.loads(line) for line in (private/"wake-observer.jsonl").read_text().splitlines()]
    stacks = {row[1]: row[2] for row in rows if row[0] == "S"}
    waking = {(ns, tid, birth): (pid, stacks.get(sid, 0)) for op, *fields in rows if op == "W"
              for ns, pid, _, tid, birth, _, _, sid in [fields]}
    wakeup = {tuple(row[1:4]): row[4] for row in rows if row[0] == "U"}
    runs = {tuple(row[1:4]): row[4] for row in rows if row[0] == "R"}
    counts = {p.pid: {"tcp": 0, "exit_pipe": 0} for p in children}
    for k, (pid, code) in waking.items():
        if code and k in runs and k in wakeup and k[0] <= wakeup[k] <= runs[k]:
            counts[pid][{1: "tcp", 2: "exit_pipe"}[code]] += 1
    return {"ok": all(all(groups.values()) for groups in counts.values()),
            "observer": observer.report, "matched_by_target": list(counts.values())}
