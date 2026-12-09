#!/usr/bin/python3
"""Build the matched classifier control from the exact original Follow-up 11 sources."""
import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "270a6ab8eaec83a5563bee70b930513e4c43cfc5"
PATCH = ROOT / "src/followup11-classifier-control.patch"
DEST = ROOT / "build/followup11-matched/scx_agent"


def build():
    DEST.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DEST.parent) as tmp:
        source = Path(tmp)
        names = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", SOURCE, "Makefile", "src"],
                                        cwd=ROOT, text=True).splitlines()
        for name in names:
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(subprocess.check_output(["git", "show", SOURCE + ":" + name], cwd=ROOT))
        with PATCH.open("rb") as patch:
            subprocess.run(["patch", "--batch", "--fuzz=0", "-s", "-p1"], cwd=source, stdin=patch, check=True)
        mapped = shlex.quote("-ffile-prefix-map=" + str(source) + "=.")
        subprocess.run(["make", "-s", "-j2", "CC=cc " + mapped, "CLANG=clang " + mapped], cwd=source, check=True)
        binary = source / "build/scx_agent"
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        os.replace(binary, DEST)
    return digest


if __name__ == "__main__":
    print(build())
