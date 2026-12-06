#!/usr/bin/env python3
"""Prepare a pinned instance's Python dependencies for an unprivileged native shell."""

import argparse
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

from benchmark_grader import candidate_row, grading_pins


def pin(instance):
    image, _ = grading_pins(*candidate_row(instance))
    return image["repository"] + "@" + image["platform_manifest_digest"]


def prepare(instance, destination):
    """Copy only the testbed Conda prefix from a stopped, locally cached image."""
    reference = pin(instance)
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / "runtime"
        stage.mkdir()
        cid = subprocess.check_output(
            ["docker", "create", "--pull", "never", "--network=none", "--read-only", "--cap-drop=ALL",
             "--security-opt=no-new-privileges", "--entrypoint", "/bin/true", reference], text=True).strip()
        try:
            subprocess.run(["docker", "cp", cid + ":/opt/miniconda3/envs/testbed", str(stage / "env")],
                           check=True)
        finally:
            subprocess.run(["docker", "rm", cid], stdout=subprocess.DEVNULL, check=True)
        prefix = stage / "env"
        # Conda can package upstream test fixtures containing public Git history.
        # Remove their metadata in staging before exposing the dependency prefix.
        for path in sorted(prefix.rglob(".git"), reverse=True):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        for path in prefix.rglob("*"):
            if path.name == ".git" or (path.is_symlink() and not path.resolve().is_relative_to(prefix)):
                raise ValueError("runtime prefix contains history or an external symlink")
        if instance == "matplotlib__matplotlib-23987":
            # Preserve this editable install's namespace registration while
            # resolving mpl_toolkits at the working checkout's lib directory.
            namespace = prefix / "lib/python3.11/site-packages/matplotlib-nspkg.pth"
            contents = namespace.read_text()
            if namespace.is_symlink() or contents.count("'/testbed/lib'") != 1:
                raise ValueError("unexpected Matplotlib editable namespace metadata")
            namespace.write_text(contents.replace("'/testbed/lib'", "os.environ['PYTHONPATH']"))
        if not (prefix / "bin/python").is_file():
            raise ValueError("pinned prefix lacks Python")
        # Installed console scripts have shebangs pointing to /opt/miniconda3.
        # Launch pytest via the relocated interpreter without changing its prefix.
        commands = stage / "commands"
        commands.mkdir()
        for name in ("python", "python3"):
            (commands / name).symlink_to("../env/bin/python")
        pytest = commands / "pytest"
        pytest.write_text("#!/bin/sh\nexec " + shlex.quote(str(destination / "env/bin/python")) +
                          ' -m pytest "$@"\n')
        pytest.chmod(0o755)
        (stage / "image.json").write_text(json.dumps({"instance": instance, "reference": reference}) + "\n")
        stage.rename(destination)


def runtime_environment(runtime, workspace, instance):
    """Return working-shell environment variables and the pinned public image reference."""
    runtime, workspace = Path(runtime), Path(workspace)
    if not runtime.is_absolute() or runtime.resolve(strict=True) != runtime or not workspace.is_absolute():
        raise ValueError("expected canonical runtime and absolute workspace paths")
    metadata = json.loads((runtime / "image.json").read_bytes())
    reference = pin(instance)
    if (metadata != {"instance": instance, "reference": reference}
            or not (runtime / "commands/pytest").is_file()):
        raise ValueError("unrecognized benchmark runtime")
    # Editable installs point to the image's /testbed. Select the working copy.
    paths = {"astropy/astropy": ".", "matplotlib/matplotlib": "lib", "pytest-dev/pytest": "src"}
    _, candidate = candidate_row(instance)
    source = str(workspace / paths[candidate["repo"]])
    # The rerunfailures plugin opens an IPv4 server socket at pytest startup,
    # even for one non-retried test. Use the same offline setting in every image.
    variables = {"PATH": f"{runtime}/commands:{runtime}/env/bin:/usr/local/bin:/usr/bin:/bin",
                 "PYTHONPATH": source, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
                 "PYTEST_ADDOPTS": "-p no:rerunfailures"}
    return variables, reference


def runtime_settings(runtime, workspace, instance):
    """Return Codex configuration overrides for the native tool shell."""
    variables, reference = runtime_environment(runtime, workspace, instance)
    return [f"shell_environment_policy.set.{key}={json.dumps(value)}"
            for key, value in variables.items()], reference


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    prepare(args.instance, args.destination)
