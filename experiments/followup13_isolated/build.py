#!/usr/bin/python3
"""Materialize the isolated acquisition runtime from the last published FU13 release."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = "e7621d5125b21a3b32fa0d230639fe18f1b70746"
NATIVE_BASE = "270a6ab8eaec83a5563bee70b930513e4c43cfc5"
BUILD = ROOT / "build/followup13-isolated"
VARIANT = "followup13-isolated"
ACQUISITION_FILES = ("build.py", "client_overlay.py", "account_overlay.py", "gate.c",
                     "scheduler_hook.py", "isolated_account.py", "native.patch")
sys.path.insert(0, str(HERE))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def edit(path, old, new):
    source = path.read_text()
    if source.count(old) != 1:
        raise ValueError(f"unexpected frozen input {path.name} for {old[:50]!r}")
    path.write_text(source.replace(old, new))


def checkout(tree):
    paths = ["scripts", "src", "docs/evidence", "Makefile", "requirements"]
    with subprocess.Popen(["git", "archive", BASE, *paths], cwd=ROOT, stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
            archive.extractall(tree, filter="data")
        if proc.wait():
            raise RuntimeError("the pinned acquisition source could not be read")


def build_binaries(tree):
    # The original FU13 build selected these four files and the other Makefile inputs
    # from NATIVE_BASE. They have the same content in BASE before the two patches.
    subprocess.run(["git", "diff", "--exit-code", NATIVE_BASE, BASE, "--", "Makefile",
                    "src/*.c", "src/*.h"], cwd=ROOT, check=True)
    for patch in (tree / "src/followup13-overhead.patch", HERE / "native.patch"):
        with patch.open("rb") as stream:
            subprocess.run(["patch", "--batch", "--fuzz=0", "-s", "-p1"], cwd=tree, stdin=stream, check=True)
    mapped = shlex.quote("-ffile-prefix-map=" + str(tree) + "=.")
    subprocess.run(["make", "-s", "-j2", "CC=cc " + mapped, "CLANG=clang " + mapped], cwd=tree, check=True)
    gate = tree / "build/isolated-hook-gate"
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", str(HERE / "gate.c"),
                    "-o", str(gate)], check=True)
    return {"loader_sha256": digest(tree / "build/scx_agent"), "gate_sha256": digest(gate)}


def stage_python(tree, pins):
    from client_overlay import apply as apply_client
    from account_overlay import apply as apply_account

    scripts = tree / "scripts"
    for name in ("scheduler_hook.py", "isolated_account.py"):
        shutil.copyfile(HERE / name, scripts / name)
    apply_client(tree)
    apply_account(tree)
    policy = scripts / "benchmark_e2e_policy.py"
    edit(policy, '"build/followup13/scx_agent"', '"build/scx_agent"')
    edit(policy, "1ff0789f2a760305b8ab048fd34cfffb6dba4951d688a6ab1f8af761e5850392", pins["loader_sha256"])
    edit(policy, '"cse13-scx-" if self.overhead', '"cse13i-scx-" if self.overhead')
    observer = scripts / "benchmark_e2e_observe.py"
    edit(observer, 'b"benchmark_e2e_hook",', 'b"isolated-hook-gate", b"scheduler_hook.py", b"benchmark_e2e_hook",')
    native = scripts / "benchmark_e2e_native.py"
    edit(native, '"benchmark_f09_result", "benchmark_f09_fidelity",',
         '"isolated_account", "overhead_measurement", "benchmark_f09_result", "benchmark_f09_fidelity",')
    runner = scripts / "run_overhead.py"
    edit(runner, 'Path("/var/lib/cse506-followup13")', 'Path("/var/lib/cse506-followup13-isolated")')
    edit(runner, "v2-f09-overhead-r{rep}", "v2-f09-overhead-isolated-r{rep}")
    edit(runner, "from overhead_measurement import", "from isolated_account import validate_terminal\nfrom overhead_measurement import")
    edit(runner, 'measure = raw["overhead"]', 'measure = raw["overhead"]\n    validate_terminal(measure, arm)')
    edit(runner, 'result.update(makespan_ns=', 'result.update(variant="followup13-isolated", protocol_sha256=base["protocol_sha256"],\n                  loader_sha256=arm["loader_sha256"], makespan_ns=')
    edit(runner, 'if not valid:\n        return result', '''if not valid:
        result["agent_checks"] = [{k: a[k] for k in ("instance_id", "ok", "reason", "verification_site") if k in a}
                                  for a in raw.get("agents", [])]
        return result''')
    edit(runner, "return dict(schema=1,", 'return dict(**ISOLATED_IDENTITY, schema=2,')
    identity = dict(campaign=VARIANT, variant=VARIANT, acquisition_base=BASE, gate_sha256=pins["gate_sha256"],
                    isolated_patch_sha256=digest(HERE / "native.patch"),
                    overlay_sha256={name: digest(HERE / name) for name in ACQUISITION_FILES})
    edit(runner, 'STATE = Path(', "ISOLATED_IDENTITY = " + repr(identity) + "\nSTATE = Path(")
    edit(runner, "check(digest(OVERHEAD_LOADER)", '''check(digest(SCRIPTS.parent / "build/isolated-hook-gate") == ISOLATED_IDENTITY["gate_sha256"],
              "wrong lifecycle gate")
        check(digest(OVERHEAD_LOADER)''')
    return identity


def prepare(inspect_only=False):
    BUILD.mkdir(parents=True, exist_ok=True)
    # Acquisition is addressed by its inputs. Rebuilds never edit a tree in use.
    with tempfile.TemporaryDirectory(dir=BUILD) as scratch:
        tree = Path(scratch) / "tree"
        tree.mkdir()
        checkout(tree)
        pins = build_binaries(tree)
        if inspect_only:
            return pins
        if pins != json.loads((HERE / "pins.json").read_text()):
            raise ValueError(f"unexpected measurement build {pins}")
        identity = stage_python(tree, pins)
        version = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
        dest = BUILD / ("runtime-" + version)
        if not dest.exists():
            tree.rename(dest)
        link = Path(scratch) / "current"
        link.symlink_to(dest.name)
        os.replace(link, BUILD / "current")
        return {"runtime": str(dest), **pins}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--print-pins", action="store_true", help="compile and print the host's two executable digests")
    print(json.dumps(prepare(parser.parse_args().print_pins), indent=2))
