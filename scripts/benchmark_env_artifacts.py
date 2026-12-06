"""Restore only ignored build products from the pinned, ungraded pilot images."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from benchmark_grader import candidate_row, git, grading_pins


# Every named file below is generated and explicitly ignored by the pinned
# upstream project. Compiled CPython extensions also live next to their sources.
PRODUCTS = {
    "astropy__astropy-7746": ("astropy", ("astropy/version.py", "astropy/cython_version.py",
                                        "astropy/_erfa/core.py")),
    "matplotlib__matplotlib-23987": ("lib/matplotlib", ("lib/matplotlib/_version.py",)),
    "pytest-dev__pytest-5221": ("src/_pytest", ("src/_pytest/_version.py",)),
}
EXTENSION = re.compile(r"[A-Za-z0-9_]+\.(?:abi3|cpython-[0-9]+[a-z]*-x86_64-linux-gnu)\.so")

# Do not export the whole image, its checkout, its .git directory, or tests.
# -P is find's default: directory symlinks are never followed.
PRODUCT_TAR = r"""
set -euo pipefail
cd /testbed
pkg=$1
shift
{
    if [[ "$pkg" != "src/_pytest" ]]; then
        find "$pkg" \( -type d \( -name tests -o -name test -o -name '.*' \) -prune \) -o \
            \( -type f -name '*.so' -print0 \)
    fi
    printf '%s\0' "$@"
} | tar --create --file=- --null --verbatim-files-from --files-from=-
"""


def allowed(name, pkg, named):
    path = Path(name)
    if name in named:
        return True
    return (pkg != "src/_pytest" and path.is_relative_to(pkg) and str(path) == name
            and all(re.fullmatch(r"[A-Za-z0-9_]+", part)
                    and part not in {"tests", "test"} for part in path.parent.parts)
            and EXTENSION.fullmatch(path.name) is not None)


def extract_build_artifacts(instance_id, workspace):
    """Prepare a fresh base checkout before starting the native client or timer."""
    if os.geteuid() == 0:
        raise ValueError("prepare public build products as the unprivileged operator")
    inventory, candidate = candidate_row(instance_id)
    image, _ = grading_pins(inventory, candidate)
    pkg, named = PRODUCTS[instance_id]
    workspace = Path(workspace)
    if (workspace != workspace.resolve(strict=True) or workspace.stat().st_uid != os.getuid()
            or git("rev-parse", "HEAD", cwd=workspace).decode().strip() != candidate["base_commit"]
            or git("status", "--porcelain", cwd=workspace)):
        raise ValueError("build products require a fresh, owned, pinned checkout")
    image_ref = image["repository"] + "@" + image["platform_manifest_digest"]
    command = ["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
               "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
               "--entrypoint=/bin/bash", image_ref, "-c", PRODUCT_TAR, "extract", pkg, *named]
    with tempfile.TemporaryDirectory(dir=workspace) as folder:
        stage = Path(folder)
        hashes = {}
        total = 0
        with subprocess.Popen(command, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL) as process:
            try:
                with tarfile.open(fileobj=process.stdout, mode="r|*") as archive:
                    for item in archive:
                        if (not allowed(item.name, pkg, named) or not item.isreg()
                                or not 0 < item.size <= 80 * 1024**2 or item.name in hashes
                                or len(hashes) >= 512 or total + item.size > 512 * 1024**2):
                            raise ValueError("unexpected image build product")
                        target = workspace / item.name
                        if (target.parent != target.parent.resolve(strict=True)
                                or target.exists() or target.is_symlink()):
                            raise ValueError("build product would replace an existing path")
                        destination = stage / item.name
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with archive.extractfile(item) as src, destination.open("xb") as out:
                            shutil.copyfileobj(src, out)
                        with destination.open("rb") as content:
                            hashes[item.name] = hashlib.file_digest(content, "sha256").hexdigest()
                        total += item.size
                process.stdout.read(10240)  # Drain GNU tar's final zero padding.
                if process.wait(timeout=30) != 0:
                    raise ValueError("pinned image extraction failed")
            finally:
                process.stdout.close()
                if process.poll() is None:
                    process.kill()
        if not set(named) <= hashes.keys() or (instance_id.startswith(("astropy", "matplotlib"))
                and not any(name.endswith(".so") for name in hashes)):
            raise ValueError("pinned image lacks expected generated build products")
        # The allowlist above permits only ASCII identifiers, slashes and dots.
        ignored = git("check-ignore", "--", *hashes, cwd=workspace).splitlines()
        if set(ignored) != {os.fsencode(name) for name in hashes}:
            raise ValueError("image build product would enter the submitted patch")
        installed = []
        try:
            for name in hashes:
                os.link(stage / name, workspace / name)
                installed.append(workspace / name)
        except OSError:
            for path in installed:
                path.unlink()
            raise
    digest = hashlib.sha256()
    for name in sorted(hashes):
        digest.update(f"{name} {hashes[name]}\n".encode())
    return {"image_manifest": image["platform_manifest_digest"], "file_count": len(hashes),
            "bytes": total, "products_sha256": digest.hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", choices=PRODUCTS)
    parser.add_argument("restored_workspace", type=Path)
    arguments = parser.parse_args()
    print(json.dumps(extract_build_artifacts(arguments.instance, arguments.restored_workspace.absolute()),
                     sort_keys=True))
