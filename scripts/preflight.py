#!/usr/bin/env python3
"""Read-only host inventory; does not enable or reconfigure the scheduler."""
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError as exc:
        return str(exc)


def main():
    release = platform.release()
    config = read(f"/boot/config-{release}")
    keys = ("CONFIG_SCHED_CLASS_EXT", "CONFIG_BPF_SYSCALL", "CONFIG_DEBUG_INFO_BTF", "CONFIG_BPF_JIT")
    report = {
        "kernel": platform.uname()._asdict(),
        "cpus": os.cpu_count(),
        "allowed_cpus": sorted(os.sched_getaffinity(0)),
        "uid": os.geteuid(),
        "config": {k: next((line.split("=", 1)[1] for line in config.splitlines()
                            if line.startswith(k + "=")), "unknown") for k in keys},
        "btf": Path("/sys/kernel/btf/vmlinux").exists(),
        "sched_ext": {k: read("/sys/kernel/sched_ext/" + k)
                      for k in ("state", "enable_seq", "switch_all", "nr_rejected")},
        "tools": {k: shutil.which(k) for k in ("cc", "clang", "make", "bpftool", "pkg-config")},
        "namespaces": {k: os.readlink("/proc/self/ns/" + k) for k in ("pid", "time", "user")},
        "time_offsets": read("/proc/self/timens_offsets"),
    }
    for name, command in (("clang_version", ["clang", "--version"]),
                          ("libbpf_version", ["pkg-config", "--modversion", "libbpf"]),
                          ("bpftool_version", ["bpftool", "version"])):
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            report[name] = (result.stdout + result.stderr).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            report[name] = str(exc)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
