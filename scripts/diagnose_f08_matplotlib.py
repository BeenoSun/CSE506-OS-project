#!/usr/bin/python3
"""Classify two frozen Matplotlib shell results; never print commands, paths, or output."""
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark_gnu_stream_order import _operands, candidate_gnu_orders, compare_gnu_order, diagnostic_kind, reconstruct_gnu_order
from benchmark_listing_capture import FIFTH_COMMAND_SHA256, WORKSPACE
from benchmark_listing_clock import reconstruct_fifth
from benchmark_listing_fidelity import _load_witnesses
from benchmark_listing_match import native_body
from benchmark_listing_model import model_stdout, verify_structured_pair
from benchmark_listing_proof import _minutes, _read
from benchmark_result_match import canonical_tool_output, tool_result_evidence
from benchmark_protocol import NATIVE_PROFILE
from benchmark_tape import read_tape_with_digest
from benchmark_tool_result_evidence import FILENAME, _sealed_calls, recorded_tool_results
from restricted_hook import digest


TAPE_SHA = "f0db3efb1982a5d70cd50ef9db1615c47615d958a9d60f778e148a234a77b25a"
SIXTH_SHA = "5ec6c913369a7fe1d2bf4c5cefe836e8a4e5b435dadbd418052865cbe4df61d1"
TRIALS = {5: ("r2-tool-only-low-B3", "r3-mixed-high-B1"),
          6: ("r1-mixed-high-B2", "r2-mixed-low-B2", "r3-mixed-low-B2", "r3-mixed-low-B3", "r3-tool-only-high-B1")}
WORDS = frozenset(("ls grep rg find git sed cat head tail sort uniq cut tr awk printf echo pwd which whereis lsblk "
                   "wc xargs stat file python python3 pytest make test env command pkg-config ldd pip pip3 "
                   "readlink realpath read cd for do done if then else fi while exit ls-files rev-parse status diff "
                   "uname date basename dirname id type source export strings lsmod fd fdfind sleep timeout "
                   "nproc lscpu getconf printenv pytest py.test /dev/null /tmp /proc /usr/local/bin /usr/local/lib /opt "
                   "-r -R -n -E -nE -rn -a -al -la -l -L -m -i -I -c -name -iname -path -type -maxdepth "
                   "-print -print0 -exec --version --files --sort --no-heading --line-number --hidden --ignored "
                   "--short --help --exclude-dir --color=never --is-shallow-repository -20 -35 -45 "
                   "| || && ; >& > >> < << & ( )").split())
BASENAMES = frozenset(("setup.py setup.cfg pyproject.toml pytest.ini Makefile README.rst README.md __init__.py "
                       "axis.py axes.py figure.py _base.py _axes.py gridspec.py cbook.py conftest.py "
                       "test_axes.py test_axis.py test_figure.py test_subplots.py").split())


def command_shape(command):
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    tokens = list(lex)
    known = [v if v in WORDS else Path(v).name if Path(v).name in BASENAMES else "<argument>" for v in tokens]
    collapsed = [v for i, v in enumerate(known) if v != "<argument>" or not i or known[i - 1] != v]
    return {"token_count": len(tokens), "recognized_syntax": collapsed[:160],
            "heredoc": "<<" in command, "redirects_stderr": "2>" in command,
            "python_listing_or_set": bool(re.search(r"\b(os\.listdir|glob|rglob|walk|frozenset|set)\s*\(", command))}


def operand_classes(command):
    def category(path):
        for root in ("/tmp", "/proc", "/usr/local", "/usr", "/var", "/opt", "/dev", "/etc", "/home"):
            if path == root:
                return root + " root"
            if path.startswith(root + "/"):
                return root + " descendant"
        if path == "/":
            return "filesystem root"
        if path in (".", "./"):
            return "checkout root"
        if path.startswith(("../",)) or path == "..":
            return "checkout parent"
        if path.startswith("/"):
            return "other absolute"
        return "relative checkout path"
    return {tool: dict(Counter(category(path) for path in values)) for tool, values in _operands(command).items()}


def body_shape(raw, command):
    rows = raw.splitlines()
    kinds = Counter()
    for row in rows:
        if re.match(r"\S+:\d+:", row):
            kinds["filename_line_number"] += 1
        elif re.match(r"^[bdcpls-][rwxStTs-]{9}[.+@]? +\d+", row):
            kinds["long_listing"] += 1
        elif re.match(r"^(?:/|\./|lib/|src/|tests?/)", row):
            kinds["path_prefix"] += 1
        elif not row.strip():
            kinds["empty"] += 1
        else:
            kinds["other"] += 1
    operands = _operands(command)
    error_kinds = Counter(k for line in raw.splitlines(keepends=True) if (k := diagnostic_kind(line, operands)))
    return {"typed_operand_errors": dict(error_kinds),
            "any_ls_diagnostics": sum(row.startswith("ls:") for row in rows),
            "any_grep_diagnostics": sum(row.startswith("grep:") for row in rows),
            "any_find_diagnostics": sum(row.startswith("find:") for row in rows),
            "line_count": len(rows), "bytes": len(raw.encode()), "line_kinds": dict(kinds),
            "unique_lines": len(set(rows)), "clipped": "chars truncated" in raw}


def reconstruct_list_stream(command, original, target, minutes):
    from benchmark_listing_clock import DIRECTORY, MOUNT_CLOCKS, ROOT_NAMES

    location = list(re.finditer(r"^total [0-9]+\n", original, re.MULTILINE))[-1].start()
    original_suffix = original[location:]
    suffix_rows = original_suffix.splitlines(keepends=True)
    if len(suffix_rows) != len(ROOT_NAMES) + 1:
        return None
    parsed = [DIRECTORY.fullmatch(line) for line in suffix_rows[1:]]
    if any(not m or m["name"] != name for m, name in zip(parsed, ROOT_NAMES)):
        return None
    columns, nlink, offset = [], None, len(suffix_rows[0])
    for row, m in zip(suffix_rows[1:], parsed):
        if m["name"] in MOUNT_CLOCKS:
            columns.append(tuple(offset + k for k in m.span("minute")))
        if m["name"] == "proc":
            nlink = (*[offset + k for k in m.span("links")], int(m["links"]))
        offset += len(row)
    if nlink is None:
        return None
    prefix_states = {}
    for candidate in candidate_gnu_orders(command, original, limit=4096):
        # When stderr appears after the root listing, move it out temporarily for clock substitution.
        total = candidate.find(original_suffix)
        if total < 0:
            continue
        prefix, tail = candidate[:total], candidate[total+len(original_suffix):]
        prefix_states.setdefault((prefix, tail), sha256(prefix.encode("ascii")))
    start, end, original_count = nlink
    for minute in minutes:
        updated = bytearray(original_suffix.encode("ascii"))
        for a, b in columns:
            updated[a:b] = minute.encode("ascii")
        for count in range(max(2, original_count-256), original_count+257):
            root_data = updated[:start] + str(count).encode("ascii") + updated[end:]
            for (prefix, tail), state in prefix_states.items():
                h = state.copy()
                h.update(root_data)
                h.update(tail.encode("ascii"))
                if h.hexdigest() == target:
                    return prefix + root_data.decode("ascii") + tail
    return None


def qualified_sixth(call, exchanges, source):
    """Read the original through the very same immutable witness validator used by measured trials."""
    from benchmark_e2e_shell_witness import INSTANCE, PATH, _bytes, load_shell_witness, open_shell_witness
    if not PATH.exists():
        return None
    key = digest(call["call_id"])
    native = {**source, "call_id_sha256": key, "actual_kind": "command_execution", "model_index": 5}
    with open_shell_witness(INSTANCE, enabled=True) as fd:
        entries = load_shell_witness(fd, instance=INSTANCE, tape_sha256=TAPE_SHA, exchanges=exchanges,
                                          workspace=str(WORKSPACE), original=[native])
        archive = json.loads(_bytes(fd))
    entry = entries[key]
    seen = archive["observation"]
    if (entry.model_index, entry.exchange_index, seen["input_index"]) != (5, 6, 17):
        raise ValueError("unexpected Matplotlib result position")
    item = {"type": "function_call_output", "call_id": call["call_id"], "output": entry.output}
    if seen["has_result_id"]:
        item["id"] = "<client-result>"
    pieces = native_body(entry.output)
    if not pieces:
        raise ValueError("unrecognized qualified wrapper")
    return archive["native"]["output"], item, pieces



def sixth_status(command, call, qualification, failed_native_sha, failed_result):
    original, item, (header, visible) = qualification
    candidate = reconstruct_gnu_order(command, original, failed_native_sha)
    if candidate is None:
        return {"native_match": False, "wire_match": False}
    if original == visible:
        replacement = candidate
    elif original.isascii() and model_stdout(original) == visible:
        replacement = model_stdout(candidate)
    else:
        return {"native_match": True, "wire_match": False}
    value = item["output"]
    text = header + replacement
    output = text if isinstance(value, str) else [{**value[0], "text": text}]
    result = tool_result_evidence(canonical_tool_output({**item, "output": output}, call, str(WORKSPACE)), call)
    proof = compare_gnu_order(command, original, candidate)
    return {"native_match": True, "wire_match": result == failed_result, "typed_order": proof is not None}


def diagnose():
    task = WORKSPACE.parent.parent
    instance = task.name
    tape = task / "record-relay/tape.json"
    exchanges, stamp = read_tape_with_digest(tape, instance, workflow_profile=NATIVE_PROFILE)
    if stamp != TAPE_SHA:
        raise ValueError("unrecognized frozen tape")
    witnesses = _load_witnesses(tape, stamp, exchanges)
    sealed = (recorded_tool_results(tape, instance, str(WORKSPACE))
              if tape.with_name(FILENAME).is_file() else {})
    owner = (task / "work/record-client").stat().st_uid
    if owner in (0, tape.stat().st_uid):
        raise ValueError("unexpected client owner")
    output = {}
    for action, command_sha in ((5, FIFTH_COMMAND_SHA256), (6, SIXTH_SHA)):
        calls = _sealed_calls(exchanges[action - 1])
        if len(calls) != 1:
            raise ValueError("unrecognized number of model calls")
        key, call = next(iter(calls.items()))
        command = json.loads(call["arguments"])["cmd"]
        if (call.get("type") != "function_call" or call.get("name") not in ("exec_command", "functions.exec_command")
                or sha256(command.encode()).hexdigest() != command_sha):
            raise ValueError("unrecognized original command")
        expected = next(r for r in exchanges[action]["request_components"]["tool_results"] if r["call_id_sha256"] == key)
        if expected["status"] != "executed_success":
            raise ValueError("unexpected status")
        entry = sealed.get(key)
        witness = witnesses.get(call["call_id"])
        earlier, _ = _read(task / "work/record-client/native-tools.jsonl", owner, lines=True)
        originals = [r for r in earlier if r.get("event") == "item.completed"]
        source = originals[action - 1]
        if source.get("command_sha256") != command_sha or source.get("exit_code") != 0:
            raise ValueError("native record differs from signed command")
        report = {"command": command_shape(command), "operand_classes": operand_classes(command), "sidecar_value": entry is not None,
                  "historical_full_listing": witness is not None, "failed_native_receipts": 0,
                  "matching_historical_status": 0, "native_alternatives": set(), "failed_bodies_in_journal": 0}
        qualification = qualified_sixth(call, exchanges, source) if action == 6 else None
        if qualification:
            report["concurrent_original_verified"] = True
            report["captured_native_body"] = body_shape(qualification[0], command)
            report["model_visible_is_full_native"] = qualification[0] == qualification[2][1]
        historical = witness.original if witness else None
        if historical is not None and sha256(historical.encode()).hexdigest() != source["output_sha256"]:
            raise ValueError("original listing source disagrees with native action")
        if entry:
            value = native_body(entry.output)
            if value is not None:
                report["sealed_model_body"] = body_shape(value[1], command)
        if historical is not None:
            report["original_full_body"] = body_shape(historical, command)
        for name in TRIALS[action]:
            label = "e2e-" + name + "-a1"
            raw, info = _read(task / "work" / (label + "-client") / "native-tools.jsonl", owner, lines=True)
            actions = [r for r in raw if r.get("event") == "item.completed"]
            current = actions[-1]
            if len(actions) != action or current.get("command_sha256") != command_sha or current.get("exit_code") != 0:
                raise ValueError("unexpected failed action sequence")
            try:
                journal, _ = _read(task / (label + "-relay") / "journal.jsonl", tape.stat().st_uid, lines=True)
            except (OSError, ValueError):
                report.setdefault("unavailable_failed_journals", []).append(name)
                continue
            failures = [r for r in journal if r["type"] == "divergence" and r.get("index") == action]
            if len(failures) != 1:
                raise ValueError("unexpected failed replay")
            err = failures[0]
            observed = next(r for r in err["request_components"]["tool_results"] if r["call_id_sha256"] == key)
            report["matching_historical_status"] += observed["status"] == expected["status"]
            report["failed_bodies_in_journal"] += any(k in err for k in ("request", "input", "raw_request", "output"))
            report["failed_native_receipts"] += 1
            report["native_alternatives"].add(current["output_sha256"])
            if qualification is not None:
                report.setdefault("qualified_native_and_model_per_trial", {})[name] = sixth_status(
                    command, call, qualification, current["output_sha256"], observed)
            if historical is not None and action == 5:
                clock = info.st_mtime_ns - raw[-1]["ts_ns"] + current["ts_ns"]
                try:
                    rebuilt = reconstruct_fifth(historical.encode("ascii"), current["output_sha256"], _minutes(clock, 3))
                    verify_structured_pair(command, call["call_id"], historical, rebuilt,
                                           expected["output_sha256"], observed["output_sha256"])
                except (UnicodeError, ValueError):
                    matched = False
                else:
                    matched = True
                report.setdefault("both_hashes_explained_by_list_clock_and_nlink", {})[name] = matched
                if matched:
                    continue
                # The fifth command ends with an authenticated root listing. The SHA state of each
                # reordered prefix is independent of the six mount clock cells and proc link count.
                rebuilt = reconstruct_list_stream(command, historical, current["output_sha256"], _minutes(clock, 2))
                both = False
                if rebuilt is not None:
                    try:
                        verify_structured_pair(command, call["call_id"], historical, rebuilt,
                                               expected["output_sha256"], observed["output_sha256"])
                    except ValueError:
                        pass
                    else:
                        both = True
                report.setdefault("both_hashes_explained_by_stream_and_list_clock", {})[name] = both

        report["native_alternatives"] = len(report["native_alternatives"])
        output[str(action)] = report
    return {"ok": True, "instance_id": instance, "actions": output}


if __name__ == "__main__":
    try:
        if len(sys.argv) != 1 or os.getuid() != os.geteuid() or os.getuid() != 0:
            raise ValueError("owner-only fixed-path diagnosis")
        result = diagnose()
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration, RuntimeError):
        result = {"ok": False, "reason": "frozen_saved_evidence_not_verified"}
    print(json.dumps(result, sort_keys=True))
    sys.exit(0 if result["ok"] else 1)
