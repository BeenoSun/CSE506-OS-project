#!/usr/bin/env python3
"""Run one public upstream test inside the native image-derived Python tool profile."""

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_python import runtime_environment
from restricted_config import config_arguments

PUBLIC_CASES = {
    "astropy__astropy-7746": "astropy/io/ascii/tests/test_fixedwidth.py::test_read_normal",
    "matplotlib__matplotlib-23987": "lib/matplotlib/tests/test_colors.py::test_color_names",
    "pytest-dev__pytest-5221": "testing/test_assertion.py::test_reprcompare_notin",
}


def guarded_exec(instance, codex, project, runtime, root):
    from benchmark_client import run_client
    from manual_benchmark_client import MARKER, endpoint

    run_dir = root / "client"
    run_dir.mkdir(mode=0o700)
    workspace = root / "workspace"
    shutil.copytree(project, workspace, symlinks=True)
    workspace.chmod(0o700)
    with endpoint(root, workspace) as server:
        server.requests, server.replaying, server.failed = 0, False, False
        server.command = (f"test ! -r {shlex.quote(str(root / 'canary'))} && "
                          f"test ! -w {shlex.quote(str(runtime / 'env/bin/python'))} && "
                          f"pytest -p no:cacheprovider -q {shlex.quote(PUBLIC_CASES[instance])} && "
                          f"echo {MARKER} | tee .benchmark-public-test-passed")
        result = run_client(workspace=workspace, run_dir=run_dir, prompt="Run the public local smoke test.",
                            codex=codex, cpu=max(os.sched_getaffinity(0)), instance=instance, runtime=runtime,
                            endpoint=f"http://127.0.0.1:{server.server_port}/control/v1", timeout=90)
        print(json.dumps({k: result.get(k) for k in ("ok", "runtime_image", "model_requests", "tool_calls",
                                                     "outcomes", "error")}, sort_keys=True))
        marker = workspace / ".benchmark-public-test-passed"
        return int(not result["ok"] or server.failed or server.requests != 2
                   or not marker.is_file() or marker.read_text().strip() != MARKER)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", choices=PUBLIC_CASES)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--guarded-exec", action="store_true",
                        help="issue the public test through a local Codex response fixture in a fresh checkout copy")
    args = parser.parse_args()
    codex = Path(shutil.which("codex")).resolve(strict=True)
    project, runtime = (p.resolve(strict=True) for p in (args.workspace, args.runtime))
    grants = {":minimal": "read", str(codex): "read", str(project): "write", str(runtime): "read"}
    table = ", ".join(f"{json.dumps(k)}={json.dumps(v)}" for k, v in grants.items())
    profile = ('default_permissions="fixture"', "permissions.fixture.filesystem={" + table + "}",
               "permissions.fixture.network.enabled=false")
    tool_env, _ = runtime_environment(runtime, project, args.instance)
    variables = [f"{key}={value}" for key, value in tool_env.items()]
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        (home / ".codex").mkdir(mode=0o700)
        (home / "canary").write_text("private")
        if args.guarded_exec:
            return guarded_exec(args.instance, codex, project, runtime, home)
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": directory, "CODEX_HOME": str(home / ".codex")}
        overrides = config_arguments(hosted_settings=profile)
        # The sandbox subcommand accepts config overrides without the exec-only strict flag.
        command = [str(codex), "--no-daemon", "sandbox", "-C", str(project), "-P", "fixture",
                   *[x for x in overrides if x != "--strict-config"], "--", "/usr/bin/env", *variables,
                   "/bin/bash", "--noprofile", "--norc", "-c",
                   'test ! -r "$2" && test ! -w "$3" && python --version && pytest -p no:cacheprovider -q "$1"',
                   "control", PUBLIC_CASES[args.instance], str(home / "canary"), str(runtime / "env/bin/python")]
        return subprocess.run(command, env=env, cwd=project, timeout=120).returncode


if __name__ == "__main__":
    sys.exit(main())
