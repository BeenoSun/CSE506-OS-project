"""Project a model's patch into the file operations exposed by Codex exec JSONL."""
import posixpath
import re
from pathlib import PurePosixPath

from benchmark_native_actions import changes_digest


HEREDOC = re.compile(
    r"""(?:cd[ \t]+(?P<cwd>'[^'\n]+'|"[^"\\$`\n]+"|[\w./@%,+=-]+)[ \t]*&&[ \t]*)?"""
    r"""(?:apply_patch|applypatch)[ \t]*<<[ \t]*(?P<quote>['"]?)(?P<label>[A-Za-z_][A-Za-z0-9_]*)(?P=quote)[ \t]*"""
)
HEADER = re.compile(r"\*\*\* (Add File|Delete File|Update File): (.+)")
KINDS = {"Add File": "add", "Delete File": "delete", "Update File": "update"}


def _relative(name, root, cwd, *, directory=False):
    if not name or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise ValueError("invalid patch path")
    path = PurePosixPath(name)
    if path.is_absolute():
        if root is None:
            raise ValueError("absolute patch path requires a workspace")
        try:
            path = PurePosixPath(posixpath.normpath(path)).relative_to(root)
        except ValueError:
            raise ValueError("patch path outside workspace") from None
    else:
        path = PurePosixPath(posixpath.normpath(cwd / path))
    if ".." in path.parts or (not directory and not path.parts):
        raise ValueError("patch path outside workspace")
    return path


def patch_effects(text, workspace=None, *, shell=False, workdir=None):
    """Return the native path/kind digest, or None for an ordinary shell command.

    This reads no files. Paths are lexical identities within the task workspace.
    A full-shell invocation, pipes or another top-level command must be measured
    as Bash. Only a standalone heredoc (optionally after one cd) is intercepted.
    """
    if not isinstance(text, str) or "\x00" in text:
        raise ValueError("invalid patch text")
    lines = text.strip().replace("\r\n", "\n").split("\n")
    root = PurePosixPath(posixpath.normpath(workspace)) if workspace is not None else None
    if root is not None and not root.is_absolute():
        raise ValueError("expected absolute task workspace")
    cwd = PurePosixPath(".")
    if workdir is not None:
        if not isinstance(workdir, str):
            raise ValueError("invalid tool working directory")
        cwd = _relative(workdir, root, cwd, directory=True)
    if shell and lines[0].strip() != "*** Begin Patch":
        head = HEREDOC.fullmatch(lines[0])
        if not head or lines[-1] != head["label"] or head["label"] in lines[1:-1]:
            return None
        if head["cwd"]:
            name = head["cwd"]
            if name.startswith(("'", '"')):
                name = name[1:-1]
            cwd = _relative(name, root, cwd, directory=True)
        lines = "\n".join(lines[1:-1]).strip().split("\n")
    if len(lines) < 3 or lines[0].strip() != "*** Begin Patch" or lines[-1].strip() != "*** End Patch":
        raise ValueError("invalid patch boundaries")

    changes = {}
    kind = None
    moved = chunk_started = chunk_has_lines = False
    for line in lines[1:-1]:
        marker = line.strip()
        header = HEADER.fullmatch(marker)
        if header:
            if kind == "update" and not chunk_has_lines:
                raise ValueError("empty patch update chunk")
            path = str(_relative(header[2], root, cwd))
            if path in changes:
                raise ValueError("repeated patch target")
            kind = KINDS[header[1]]
            changes[path] = kind
            moved = chunk_started = chunk_has_lines = False
        elif marker.startswith("*** Move to: ") and kind == "update" and not moved and not chunk_started:
            # Native exec JSONL drops the optional move destination from the
            # update item. Validate it here; the final graded diff includes it.
            _relative(marker.removeprefix("*** Move to: "), root, cwd)
            moved = True
        elif kind == "add" and line.startswith("+"):
            continue
        elif kind == "update" and (line == "@@" or line.startswith("@@ ")):
            if chunk_started and not chunk_has_lines:
                raise ValueError("empty patch update chunk")
            chunk_started, chunk_has_lines = True, False
        elif kind == "update" and marker == "*** End of File" and chunk_has_lines:
            continue
        elif kind == "update" and (not line or line.startswith((" ", "-", "+")) and not marker.startswith("*** ")):
            chunk_started = chunk_has_lines = True
        else:
            raise ValueError("unsupported patch syntax")
    if not changes or (kind == "update" and not chunk_has_lines):
        raise ValueError("empty patch or update chunk")
    return {"changes_sha256": changes_digest(list(changes.items())), "change_count": len(changes)}
