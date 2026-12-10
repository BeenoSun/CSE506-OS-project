#!/usr/bin/python3
"""Build the matched classifier control from the exact original Follow-up 11 sources."""
import hashlib
import argparse
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "270a6ab8eaec83a5563bee70b930513e4c43cfc5"
PATCH = ROOT / "src/followup11-classifier-control.patch"
DEST = ROOT / "build/followup11-matched/scx_agent"


def build(source_commit=SOURCE, patch_file=PATCH, destination=DEST):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        source = Path(tmp)
        names = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", source_commit, "Makefile", "src"],
                                        cwd=ROOT, text=True).splitlines()
        for name in names:
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(subprocess.check_output(["git", "show", source_commit + ":" + name], cwd=ROOT))
        with patch_file.open("rb") as patch:
            subprocess.run(["patch", "--batch", "--fuzz=0", "-s", "-p1"], cwd=source, stdin=patch, check=True)
        mapped = shlex.quote("-ffile-prefix-map=" + str(source) + "=.")
        subprocess.run(["make", "-s", "-j2", "CC=cc " + mapped, "CLANG=clang " + mapped], cwd=source, check=True)
        binary = source / "build/scx_agent"
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        os.replace(binary, destination)
    return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build a separately pinned measurement loader.")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--joint-queues", action="store_true", help="build the Follow-up 12 B3 dispatch observer")
    kind.add_argument("--overhead", action="store_true", help="build the Follow-up 13 B3 CPU profiler")
    args = parser.parse_args()
    if args.overhead:
        from benchmark_e2e_policy import OVERHEAD_LOADER
        print(build(SOURCE, ROOT / "src/followup13-overhead.patch", OVERHEAD_LOADER))
    elif args.joint_queues:
        from benchmark_e2e_policy import FROZEN, JOINT_LOADER
        print(build(FROZEN, ROOT / "src/followup12-joint-depths.patch", JOINT_LOADER))
    else:
        print(build())
