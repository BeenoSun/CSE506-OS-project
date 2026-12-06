#!/usr/bin/env python3
"""Invocation-local Codex settings for restricted coding experiments.

Use with ``exec --ignore-user-config``, an empty disposable project, the reviewed
tool guard, and the existing unprivileged runner. These overrides neither edit
the user's configuration nor replace managed requirements. They are deliberately
not presented as proof that every requested restriction holds in a live run.

Sources checked against the installed parsers for 0.167.1 and 0.169.0:
https://learn.chatgpt.com/docs/config-file/config-reference
https://learn.chatgpt.com/docs/hooks
"""

import json


TESTED_CODEX_VERSIONS = ("0.167.1", "0.169.0")

# `unified_exec=false` is intentionally absent: this version ignores user
# opt-outs. `parallel_tool_calls` and `model_supports_parallel_tool_calls` are
# not supported top-level settings. A strict parser check rejects both.
_OVERRIDES = (
    "agents.enabled=false",
    "features.multi_agent=false",
    "features.apps=false",
    "features.plugins=false",
    "features.browser_use=false",
    "features.computer_use=false",
    "features.image_generation=false",
    "features.goals=false",
    "features.memories=false",
    "features.async_compaction=false",
    "features.code_mode=false",
    "features.shell_snapshot=false",
    "analytics.enabled=false",
    "feedback.enabled=false",
    'web_search="disabled"',
    'sandbox_mode="workspace-write"',
    "sandbox_workspace_write.network_access=false",
    "sandbox_workspace_write.exclude_slash_tmp=true",
    "sandbox_workspace_write.exclude_tmpdir_env_var=true",
    "allow_login_shell=false",
    "mcp_servers={}",
)


def hosted_tool_settings(codex, project, *, validation_script=None, scratch=None):
    """Bound native shell reads to the OS runtime, Codex helper, and public project."""
    # A file grant lets bubblewrap re-exec the real helper without exposing
    # the surrounding user's Codex package, config, history or native login.
    grants = {":minimal": "read", str(codex): "read", str(project): "write"}
    if validation_script is not None:
        if scratch is None:
            raise ValueError("validation requires private scratch space")
        grants[str(project)] = "read"
        grants[str(validation_script)] = "read"
        grants[str(scratch)] = "write"
    table = ", ".join(f"{json.dumps(path)}={json.dumps(mode)}" for path, mode in grants.items())
    return ('default_permissions="fixture"', "permissions.fixture.filesystem={ " + table + " }",
            'permissions.fixture.network.enabled=false')



def config_arguments(*, hosted_settings=()):
    """Return invocation-local overrides, leaving model/provider settings to the caller."""
    result = ["--strict-config"]
    for setting in _OVERRIDES:
        # Legacy sandbox settings and named permission profiles are exclusive.
        if hosted_settings and setting.startswith(("sandbox_mode=", "sandbox_workspace_write.")):
            continue
        result.extend(("-c", setting))
    for setting in hosted_settings:
        result.extend(("-c", setting))
    return result


def restrictions_manifest(installed_version):
    """Describe mechanisms and their limits, separately from live verification."""
    return {
        "installed_codex_version": installed_version,
        "parser_tested_versions": list(TESTED_CODEX_VERSIONS),
        "configuration_scope": "single invocation; use exec --ignore-user-config",
        "no_subagents": {
            "configuration": "agents.enabled=false; features.multi_agent=false",
            "scope": "native multi-agent tools disabled",
            "remaining_check": "guard disallows agent tools; check no subagent events or extra Codex launches",
        },
        "one_outstanding_model_request": {
            "configuration": "subagents, goals and async_compaction disabled",
            "enforced_by_model_hooks": False,
            "verification": "non-overlapping PreModelRequest/PostModelRequest intervals per target",
            "limitation": "model hook output cannot block a request; retries get distinct observation windows",
        },
        "sequential_foreground_tools": {
            "global_parallel_tool_setting_available": False,
            "resumable_exec_user_opt_out_honored": False,
            "guard_scope": "serialize supported PreToolUse/PostToolUse paths; original command remains active until completion",
            "limitation": "write_stdin has no separate PreToolUse; specialized tools can bypass ordinary hooks",
        },
        "no_detached_work": {
            "configuration_enforced": False,
            "guard_scope": "reject explicit background/detach forms and disallowed tools",
            "remaining_check": "prompt constraint plus command/process audit; shell-language filtering is not a complete proof",
        },
        "no_unrelated_external_requests": {
            "configuration": "native web, apps/plugins, browser/computer/image tools disabled; sandbox command network denied",
            "mcp_configuration": "ignore user config, empty project, mcp_servers={}; inspect effective managed layers separately",
            "limitation": "sandbox networking applies to commands, not the Codex model/control plane; an empty map does not erase managed configuration",
        },
        "evidence_status": "configuration mechanisms only; live observations must be verified separately",
    }
