"""Parent-owned native process gates for the three end-to-end scheduling arms."""
import array
import json
import os
from pathlib import Path
import select
import signal
import socket
import stat
import subprocess
import sys
import time

MAX_PACKET = 96 * 1024
PYTHON = "/usr/bin/python3"


def pair():
    return socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)


def send(channel, value, fd=None):
    packet = json.dumps(value, separators=(",", ":"), allow_nan=False).encode()
    if not 0 < len(packet) <= MAX_PACKET:
        raise ValueError("native launch packet exceeds bound")
    rights = [] if fd is None else [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))]
    if channel.sendmsg([packet], rights) != len(packet):
        raise OSError("incomplete native launch packet")


def receive(channel, *, descriptor=False):
    width = array.array("i").itemsize
    data, control, flags, _ = channel.recvmsg(MAX_PACKET, socket.CMSG_SPACE(width), socket.MSG_CMSG_CLOEXEC)
    fds = []
    for level, kind, raw in control:
        if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
            values = array.array("i")
            values.frombytes(raw[:len(raw) - len(raw) % width])
            fds.extend(values)
    try:
        if (not data or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC)
                or len(fds) != int(descriptor)):
            raise ValueError("incomplete native launch message")
        value = json.loads(data)
        return (value, fds.pop()) if descriptor else value
    finally:
        for fd in fds:
            os.close(fd)


class RemoteProcess:
    """Popen wait/stream interface on the ordinary-user observation side."""
    def __init__(self, channel, identity, stdout):
        self.channel, self.stdout = channel, os.fdopen(stdout, "rb")
        self.pid, self.started_ns = identity["pid"], identity["started_ns"]
        self.returncode = self.finished_ns = None

    def poll(self):
        if self.returncode is None and select.select([self.channel], [], [], 0)[0]:
            return self.wait()
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            if not select.select([self.channel], [], [], timeout)[0]:
                raise subprocess.TimeoutExpired("codex", timeout)
            final = receive(self.channel)
            self.channel.close()
            if (type(final["returncode"]) is not int or type(final["finished_ns"]) is not int
                    or final["finished_ns"] <= self.started_ns):
                raise ValueError("invalid native exit receipt")
            self.returncode, self.finished_ns = final["returncode"], final["finished_ns"]
        return self.returncode

    def terminate(self):
        os.killpg(self.pid, signal.SIGTERM)

    def kill(self):
        os.killpg(self.pid, signal.SIGKILL)


def remote_launch(fd, command, env, prompt_file):
    channel = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET, 0, fileno=fd)
    try:
        send(channel, {"command": list(map(str, command)), "env": env}, prompt_file.fileno())
        identity, out = receive(channel, descriptor=True)
        return RemoteProcess(channel, identity, out)
    except BaseException:
        channel.close()
        raise


class NativeChild:
    """Only the root direct parent performs WATCH; the gated exec already runs as the workload UID."""
    def __init__(self, channel, workspace, account, policy, cpus, port, binary, script, stderr):
        self.control, self.proc, self.gate = channel, None, None
        self.started_ns = self.finished_ns = None
        settings, prompt = receive(channel, descriptor=True)
        try:
            info = os.fstat(prompt)
            command, env = settings["command"], settings["env"]
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != account.pw_uid or info.st_size > MAX_PACKET * 16
                    or not isinstance(command, list) or not command or not all(isinstance(s, str) for s in command)
                    or command[0] != str(Path(binary).resolve(strict=True)) or not isinstance(env, dict)
                    or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
                raise ValueError("invalid unprivileged native exec request")
            self.gate, child = pair()
            self.gate.settimeout(30)
            try:
                self.proc = subprocess.Popen([PYTHON, "-E", "-s", "-B", str(script), str(child.fileno()),
                                              policy, ",".join(map(str, cpus)), str(port)],
                                             stdin=prompt, stdout=subprocess.PIPE, stderr=stderr, cwd=workspace,
                                             env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                                             user=account.pw_uid, group=account.pw_gid, extra_groups=[],
                                             start_new_session=True, pass_fds=(child.fileno(),))
            finally:
                child.close()
            send(self.gate, settings)
            if receive(self.gate) != {"ready": self.proc.pid}:
                raise ValueError("native scheduling enrollment failed")
        except BaseException:
            self.close()
            raise
        finally:
            os.close(prompt)

    def release(self):
        send(self.gate, "start")

    def started(self):
        self.started_ns = receive(self.gate)["started_ns"]
        send(self.control, {"pid": self.proc.pid, "started_ns": self.started_ns}, self.proc.stdout.fileno())
        self.proc.stdout.close()

    def reap(self, timeout, *, account_cpu=False):
        # pidfd readiness is the kernel process-exit indication; waitpid then reaps without polling.
        pidfd = os.pidfd_open(self.proc.pid)
        try:
            poller = select.poll()
            poller.register(pidfd, select.POLLIN)
            if poller.poll(timeout * 1000):
                self.finished_ns = time.monotonic_ns()
                if account_cpu:
                    _, status, usage = os.wait4(self.proc.pid, 0)
                    self.proc.returncode = code = os.waitstatus_to_exitcode(status)
                    self.wait_cpu_us = {"user": round(usage.ru_utime * 1e6), "system": round(usage.ru_stime * 1e6)}
                else:
                    code = self.proc.wait()
            else:
                self.stop()
                self.finished_ns = time.monotonic_ns()
                code = self.proc.returncode
        finally:
            os.close(pidfd)
        send(self.control, {"returncode": code, "finished_ns": self.finished_ns})

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.proc.wait(timeout=5)

    def close(self):
        self.stop()
        if self.proc is not None:
            self.proc.stdout.close()
        if self.gate is not None:
            self.gate.close()


def exec_gated(fd, policy, cpus, port):
    from benchmark_e2e_policy import enroll_current
    from restricted_config import restrict_client_tcp_port
    if os.getuid() == 0 or os.geteuid() != os.getuid():
        raise PermissionError("gated native exec requires ordinary credentials")
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET, 0, fileno=fd) as control:
        settings = receive(control)
        enroll_current(policy, cpus)
        restrict_client_tcp_port(port)
        send(control, {"ready": os.getpid()})
        if receive(control) != "start":
            raise ValueError("native start gate closed")
        send(control, {"started_ns": time.monotonic_ns()})
    command = settings["command"]
    os.execve(command[0], command, settings["env"])


if __name__ == "__main__":
    exec_gated(int(sys.argv[1]), sys.argv[2], tuple(map(int, sys.argv[3].split(","))), int(sys.argv[4]))
