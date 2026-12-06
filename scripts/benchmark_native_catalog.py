"""Give the pinned public Responses client its native freeform patch tool.

Codex rust-v0.169.0's models-manager/src/model_info.rs constructs the generic
metadata for an unlisted model. Its instruction template is the release's
codex-rs/models-manager/prompt.md, compiled into the executable. Keep that
public fallback and enable the normal freeform patch declaration on this
model. The tool handler still performs native permission and approval checks.
"""

import hashlib
import json
import mmap
import os
from pathlib import Path

from benchmark_budget import MODEL


# Source: github.com/openai/codex/blob/rust-v0.169.0/codex-rs/models-manager/prompt.md
PROMPT_START = b"You are a coding agent running in the Codex CLI,"
CATALOG_SHA256 = "c821122aba1eb988ef315dcdf41ee8aeccf07e427ebac167f64820fe51537a72"
PROMPT_SIZE = 20903
PROMPT_SHA256 = "ac8ae107a0d72fe3476b430afb161ea4e67da2e446d778aefc44828160559807"


def released_fallback_prompt(codex):
    """Use exactly the publicly released template embedded in the selected CLI."""
    with Path(codex).open("rb") as binary, mmap.mmap(binary.fileno(), 0, access=mmap.ACCESS_READ) as image:
        offset = image.find(PROMPT_START)
        while offset >= 0:
            candidate = image[offset:offset + PROMPT_SIZE]
            if hashlib.sha256(candidate).hexdigest() == PROMPT_SHA256:
                return candidate.decode("utf-8")
            offset = image.find(PROMPT_START, offset + len(PROMPT_START))
    raise ValueError("pinned Codex fallback instructions unavailable")


def prepare_catalog(run_dir, codex):
    """Produce a private single-model catalog and its replay-comparable digest."""
    # Optional fields below use the release's serde defaults. In particular,
    # the fallback leaves model-owned policies unset and retains native defaults.
    entry = {
        "slug": MODEL, "display_name": MODEL, "supported_reasoning_levels": [],
        "shell_type": "unified_exec", "visibility": "none", "supported_in_api": True,
        "priority": 99, "model_messages": {"instructions_template": released_fallback_prompt(codex)},
        "include_apps_usage_instructions": False, "support_verbosity": False,
        "truncation_policy": {"mode": "bytes", "limit": 10000},
        "context_window": 272000, "max_context_window": 272000,
        "experimental_supported_tools": [], "apply_patch_tool_type": "freeform",
    }
    data = json.dumps({"models": [entry]}, ensure_ascii=True, separators=(",", ":"),
                      sort_keys=True).encode("ascii")
    digest = hashlib.sha256(data).hexdigest()
    if digest != CATALOG_SHA256:
        raise ValueError("unexpected benchmark model catalog digest")
    path = Path(run_dir) / "native-catalog.json"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(data)
    return path, digest
