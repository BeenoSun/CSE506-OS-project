"""Screen archived pytest-9359 request-10 evidence. Fixed inputs, no execution or raw output."""
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark_e2e_grade import frozen_reference
from benchmark_practical_match import practical_request
from benchmark_protocol import STABLE_HOME_PROFILE, protocol_layout
from benchmark_result_match import EXIT_HEADER, FOOTER, _runs_pytest, _text, canonical_tool_output, tool_result_evidence
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from benchmark_tool_result_evidence import _sealed_calls, recorded_tool_results
from replay_tape import EXEC_PREFIX
from run_benchmark_cohort import SPOOL


INSTANCE = "pytest-dev__pytest-9359"
REQUEST = 9
INPUT = 29
PROGRAMS = ("pytest", "py.test", "python", "python3", "git", "ls", "cat", "rg", "grep", "sed",
            "diff", "head", "tail", "sort", "wc", "find", "pwd", "echo", "printf", "tox", "nox",
            "python3.11", "python3.10", "python3.12", "bash", "sh", "cd", "env", "timeout", "uv", "pip")
FLAGS = ("-q", "-v", "-vv", "-x", "-c", "-m", "-s", "-k", "-p", "-W", "-ra", "-rA", "-lc", "-B", "-I",
         "--collect-only", "--disable-warnings", "--maxfail", "--version", "--check", "--short", "--stat",
         "--no-header", "--color", "--tb", "--no-index", "--strict-markers", "--durations", "--basetemp")
WORDS = ("pytest.main", "subprocess", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTHONPATH", "runpytest",
         "datetime", "perf_counter", "monotonic", "time.time", "tempfile", "mktemp", "mkdtemp",
         "getpid", "--durations", "--version", "--collect-only", "git diff", "git status",
         "hash(", "id(", "repr(", "print(", "warnings", "assert ", "set(")
FEATURES = {"traceback": r"(?m)^Traceback |^E\s{2,}", "pytest_footer": r"(?m)(?:passed|failed|warnings?) in \d",
            "pytest_temp_path": r"/(?:tmp|var/tmp)/pytest-of-[^ /]+/pytest-[0-9]+",
            "temp_path": r"/tmp/[^\s:]+", "hex_address": r"0x[0-9a-fA-F]{5,}",
            "git_index": r"(?m)^index [a-f0-9]+\.\.[a-f0-9]+", "git_diff": r"(?m)^diff --git ",
            "clipping": r"(?:truncated|omitted) (?:characters|tokens)|tokens truncated|lines truncated",
            "test_progress": r"(?m)\[\s*\d+%\]", "elapsed_seconds": r"\d+\.\d+\s*(?:s|sec)\b",
            "ansi": r"\x1b\[", "warnings": r"(?im)(?:^|\s)warnings?\b", "doctest": r"(?im)^\s*>>>"}
KNOWN_NAMES = (".", "..", ".git", ".gitignore", ".git/index.lock", ".agents", ".codex", ".pytest_cache",
               "__pycache__", ".coverage", ".eggs", ".tox", ".venv", "index.lock", "workspace", "home",
               "dev", "proc", "sys", "tmp", "run", "opt", "mnt", "var", "work", "root", "lost+found")


def line_family(line):
    s = line.rstrip(b"\r\n")
    if s.decode("ascii", "replace") in KNOWN_NAMES:
        return s.decode("ascii")
    if not s:
        return "empty"
    for label, marker in (("ls_error", b"ls:"), ("find_error", b"find:"), ("git_error", b"fatal:"),
                          ("traceback", b"Traceback "), ("python_location", b'  File "'), ("pytest_error", b"E "),
                          ("git_diff", b"diff --git "), ("git_hunk", b"@@"), ("removed", b"-"), ("added", b"+")):
        if s.startswith(marker):
            return label
    return "path_token" if re.fullmatch(rb"[A-Za-z0-9_./+-]+", s) else "other"


def changes(body, target, confirms):
    """Bounded structural hypotheses from the original. A match requires two exact historical digests."""
    raw = body.encode("ascii")
    lines = raw.splitlines(keepends=True)
    n = len(lines)
    if not 1 <= n <= 256 or len(raw) > 20000:
        return {"status": "outside_search_bounds"}
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    attempts = 0
    def check(candidate, kind, start, stop, destination=-1, token=None):
        nonlocal attempts
        attempts += 1
        if sha256(candidate).digest() != target:
            return None
        return {"status": "matched_both_digests" if confirms(candidate.decode("ascii")) else "raw_digest_only",
                "operation": kind, "start_line": start, "stop_line": stop, "destination_line": destination,
                "line_family": line_family(token if token is not None else lines[start]), "candidates": attempts}
    # Remove a contiguous range, or move it to either edge (common separately drained streams).
    for i in range(n):
        for j in range(i+1,n+1):
            a,b,c = raw[:offsets[i]],raw[offsets[i]:offsets[j]],raw[offsets[j]:]
            if result := check(a+c, "remove_lines", i,j):
                return result
            if i and (result := check(b+a+c, "move_lines", i,j,0)):
                return result
            if j<n and (result := check(a+c+b, "move_lines", i,j,n)):
                return result
    # Insert one existing line or one reviewed runtime entry; test a single line move anywhere.
    insertions = set(lines) | {name.encode("ascii")+b"\n" for name in KNOWN_NAMES}
    for j,pos in enumerate(offsets):
        a,c = raw[:pos],raw[pos:]
        for token in sorted(insertions):
            if result := check(a+token+c, "insert_line", j,j,j,token=token):
                return result
    for i,line in enumerate(lines):
        a,b = offsets[i],offsets[i+1]
        for j,d in enumerate(offsets):
            if j < i:
                candidate=raw[:d]+line+raw[d:a]+raw[b:]
            elif j > i+1:
                candidate=raw[:a]+raw[b:d]+line+raw[d:]
            else:
                continue
            if result := check(candidate,"move_lines",i,i+1,j):
                return result
    # Probe swaps between independently recognizable output sections without fitting new text.
    cutpoints={0,n}
    for i,line in enumerate(lines):
        if line_family(line) in {"empty","ls_error","find_error","git_error","traceback","git_diff"}:
            cutpoints.update((i,i+1))
    cuts=sorted(cutpoints)
    if len(cuts)<=80:
        for p,i in enumerate(cuts):
            for q in range(p+1,len(cuts)):
                j=cuts[q]
                for k in cuts[q+1:]:
                    candidate=raw[:offsets[i]]+raw[offsets[j]:offsets[k]]+raw[offsets[i]:offsets[j]]+raw[offsets[k]:]
                    if result := check(candidate,"swap_sections",i,j,k):
                        return result
    return {"status":"no_match","candidates":attempts,"line_families":dict(Counter(line_family(l) for l in lines))}


def revised_changes(body, command, target, confirms):
    """Probe the two archived revised failures without proposing runtime equivalence."""
    from benchmark_gnu_stream_order import _operands, diagnostic_kind
    raw = body.encode("ascii")
    lines = raw.splitlines(keepends=True)
    operands = _operands(command)
    diagnostics = [i for i, line in enumerate(lines) if diagnostic_kind(line.decode("ascii"), operands) == "ls"]
    if len(lines) > 256 or len(raw) > 20000 or len(diagnostics) != 1:
        return {"status": "outside_search_bounds"}
    row, = diagnostics
    attempts = Counter()
    structural = {"declared_ls_line": row, "traceback_headers": [i for i, s in enumerate(lines) if s.startswith(b"Traceback ")],
                  "python_locations": [i for i, s in enumerate(lines) if s.startswith(b'  File "')],
                  "git_diff_headers": [i for i, s in enumerate(lines) if s.startswith(b"diff --git ")]}
    def check(candidate, hypothesis, **facts):
        attempts[hypothesis] += 1
        if sha256(candidate).digest() == target:
            return {"status": "matched_both_digests" if confirms(candidate.decode("ascii")) else "raw_digest_only",
                    "hypothesis": hypothesis, **facts, "candidate_counts": dict(attempts), "source_shape": structural}

    # A pipe reader can split a stdout line at its byte-buffer boundary. Preserve all
    # bytes and try the independent ls line, the leading traceback, and both together.
    leading = [(row, row + 1)]
    for begin in structural["traceback_headers"]:
        if begin < row:
            leading.extend(((begin, row), (begin, row + 1)))
    for start, stop in dict.fromkeys(leading):
        before, moved = b"".join(lines[:start]), b"".join(lines[start:stop])
        stationary = before + b"".join(lines[stop:])
        for pos in range(len(stationary) + 1):
            if pos != len(before):
                candidate = stationary[:pos] + moved + stationary[pos:]
                found = check(candidate, "move_complete_diagnostics_to_byte_offset", first_line=start, limit_line=stop,
                              destination_byte=pos, splits_line=pos not in (0, len(stationary)) and stationary[pos-1] != 10)
                if found:
                    return found

    # GNU can write its program prefix, diagnostic body, errno text and newline
    # separately. Preserve their byte order while allowing stdout between two
    # pieces. At least one position must be the old location, an edge, or a
    # 4096-byte boundary. Candidate destinations are otherwise complete lines.
    ordinary = lines[:row] + lines[row+1:]
    stdout, error = b"".join(ordinary), lines[row]
    anchors = {0, len(b"".join(lines[:row])), len(stdout), *range(4096, len(stdout), 4096)}
    cuts, end = set(anchors), 0
    for line in ordinary:
        end += len(line)
        cuts.add(end)
    pairs = sorted({tuple(sorted((fixed, boundary))) for fixed in anchors for boundary in cuts if fixed != boundary})
    for at in range(1, min(512, len(error))):
        for a, b in pairs:
            candidate = stdout[:a] + error[:at] + stdout[a:b] + error[at:] + stdout[b:]
            found = check(candidate, "stdout_between_ls_diagnostic_bytes", diagnostic_split_byte=at,
                          first_destination_byte=a, second_destination_byte=b)
            if found:
                return found

    # For a traceback ending before ls's diagnostic, consider both stderr writes
    # individually among stdout lines and common native read-buffer boundaries.
    for start in structural["traceback_headers"]:
        if start >= row:
            continue
        trace, error = b"".join(lines[start:row]), lines[row]
        ordinary = [*lines[:start], *lines[row+1:]]
        stdout = b"".join(ordinary)
        cuts, end = {0}, 0
        for line in ordinary:
            end += len(line)
            cuts.add(end)
        cuts.update(range(512, len(stdout), 512))
        ordered = sorted(cuts)
        for i, first in enumerate(ordered):
            for second in ordered[i:]:
                candidate = stdout[:first] + trace + stdout[first:second] + error + stdout[second:]
                found = check(candidate, "separate_traceback_and_ls", traceback_begin=start,
                              traceback_destination_byte=first, ls_destination_byte=second)
                if found:
                    return found

    # Compare substantive line edits and block reordering, starting from both full
    # outputs authenticated during the original study.
    moved_last = b"".join(lines[:row] + lines[row+1:] + [lines[row]])
    for label, source in (("frozen_original", raw), ("prior_ls_line_last", moved_last)):
        result = changes(source.decode("ascii"), target, confirms)
        attempts[label] += result.get("candidates", 0)
        if result["status"] in {"matched_both_digests", "raw_digest_only"}:
            return {"status": result["status"], "hypothesis": label, "change": result,
                    "candidate_counts": dict(attempts), "source_shape": structural}
    return {"status": "no_match", "candidate_counts": dict(attempts), "source_shape": structural}


def read(path, *, lines=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= 64 << 20:
            raise ValueError("invalid archive")
        return [json.loads(line) for line in stream] if lines else json.load(stream)


def record_shapes(original, exchange, workspace):
    matches = []
    for key, entry in original.items():
        if not entry.model_index < entry.exchange_index <= REQUEST:
            continue
        call = entry.call
        item = {"type": call["type"] + "_output", "call_id": call["call_id"], "output": entry.output}
        for id_field in ({}, {"id": "<client-result>"}):
            signed, _ = practical_request({"input": [call, {**item, **id_field}]}, workspace)
            if signed["input"][-1] == exchange["request"]["input"][INPUT]:
                matches.append((key, entry))
                break
    return matches


def native(path, command):
    key = sha256(command.encode("utf-8", "surrogatepass")).hexdigest()
    rows = [r for r in read(path, lines=True) if r.get("event") == "item.completed" and
            r.get("kind") == "command_execution" and r.get("command_sha256") == key]
    return rows[0] if len(rows) == 1 else None


def scope_stamps():
    """Only full hashes of the issued model calls at the reviewed, frozen positions."""
    from benchmark_e2e_gnu_result import SCOPE
    fixed = {instance: tuple(positions) for instance, (_, positions) in SCOPE.items()}
    fixed["matplotlib__matplotlib-23987"] = (4, 5)
    pins = {}
    for instance, indices in fixed.items():
        tape = protocol_layout(SPOOL, STABLE_HOME_PROFILE).jobs / instance / "record-relay/tape.json"
        exchanges, stamp = read_tape_with_digest(tape, instance, workflow_profile=PRACTICAL_PROFILE)
        if stamp != frozen_reference(instance)[0]:
            raise ValueError("unexpected source")
        pins[instance] = {}
        for model in indices:
            calls = _sealed_calls(exchanges[model])
            if len(calls) != 1:
                raise ValueError("ambiguous issued call")
            key, call = next(iter(calls.items()))
            if call["type"] != "function_call" or call["name"] not in ("exec_command","functions.exec_command"):
                raise ValueError("unexpected shell")
            args = json.loads(call["arguments"])
            pins[instance][model] = {"call_id_sha256": key,
                                    "command_sha256": sha256(args["cmd"].encode("utf-8", "surrogatepass")).hexdigest()}
    return pins


def inspect(*, revised=False):
    task = protocol_layout(SPOOL, STABLE_HOME_PROFILE).jobs / INSTANCE
    work = task / "work"
    workspace = str(work / "workspace")
    tape = task / "record-relay/tape.json"
    exchanges, stamp = read_tape_with_digest(tape, INSTANCE, workflow_profile=PRACTICAL_PROFILE)
    if stamp != frozen_reference(INSTANCE)[0]:
        raise ValueError("unexpected tape")
    original = recorded_tool_results(tape, INSTANCE, workspace)
    ex = exchanges[REQUEST]
    fields = record_shapes(original, ex, workspace)
    report = {"instance_id": INSTANCE, "request_index": REQUEST, "input_index": INPUT, "verified_sidecar": True,
              "originals_bound_to_position": len(fields)}
    preceding = _sealed_calls(exchanges[REQUEST-1])
    report["preceding_sealed_call_types"] = dict(Counter(c["type"] for c in preceding.values()))
    prior = {r["call_id_sha256"] for r in exchanges[REQUEST-1]["request_components"]["tool_results"]}
    new = {r["call_id_sha256"] for r in ex["request_components"]["tool_results"]} - prior
    report["new_results_from_preceding_calls"] = len(new & preceding.keys())
    if len(fields) == 1:
        key, entry = fields[0]
        call = entry.call
    elif not fields and len(new) == 1 and new <= preceding.keys():
        key, = new
        call, entry = preceding[key], original.get(key)
    else:
        return report
    report["unique_new_call_at_failed_request"] = new == {key} and key in preceding
    report["original_model_visible_value_available"] = entry is not None
    report["ordinary_shell"] = call.get("name") in ("exec_command", "functions.exec_command")
    if not report["ordinary_shell"]:
        return report
    args = json.loads(call["arguments"])
    cmd = args["cmd"]
    original_native = native(work / "record-client/native-tools.jsonl", cmd)
    receipt = [r for r in ex["request_components"]["tool_results"] if r["call_id_sha256"] == key]
    if len(receipt) != 1 or not original_native:
        raise ValueError("unbound native record")
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        tokens = []
    report.update(original_exit=original_native["exit_code"], original_receipt_status=receipt[0]["status"],
                  recognized_pytest_invocation=_runs_pytest(args),
                  command_programs=[p for p in PROGRAMS if re.search(r"(?<![\w.])"+re.escape(p)+r"(?![\w.])",cmd)],
                  command_flags=[f for f in FLAGS if any(t.split("=", 1)[0] == f for t in tokens)],
                  command_features=[k for k in WORDS if k in cmd], command_shell_shapes={
                      "pipeline": "|" in cmd, "heredoc": "<<" in cmd, "and": "&&" in cmd,
                      "newline": "\n" in cmd, "sequence": ";" in cmd,
                      "environment_assignment": any(re.match(r"^[A-Z][A-Z_0-9]*=", t) for t in tokens)})
    if entry is not None:
        value = _text(entry.output)
        header = EXEC_PREFIX.match(value) or EXIT_HEADER.match(value)
        out = value[header.end():] if header else value
        report.update(original_model_index=entry.model_index, original_first_receiving_index=entry.exchange_index,
                      original_body_matches_full_cli=sha256(out.encode("utf-8", "surrogatepass")).hexdigest() == original_native["output_sha256"],
                      original_lines=len(out.splitlines()), original_printable_ascii=out.isascii(),
                      header_recognized=header is not None,
                      final_pytest_summary=bool(FOOTER.fullmatch(out.rstrip("\r\n").rsplit("\n",1)[-1])),
                      body_features=[k for k,pat in FEATURES.items() if re.search(pat, out)])
    base = Path("/var/lib/cse506-followup08")
    status = read((base / "reliability-v2" if revised else base) / "status.json")
    selected = {"r2-transition_only-high-B2", "r2-transition_only-high-B3"}
    failures, raw_hashes, wire_hashes, exits, verified = 0, set(), set(), Counter(), Counter()
    for trial in status["trials"]:
        if revised and trial["trial_id"] not in selected:
            continue
        agents = [r for r in trial["agents"] if r["instance_id"] == INSTANCE and not r["ok"]]
        if not agents:
            continue
        trial_id = trial["trial_id"]
        if not re.fullmatch(r"r[1-3]-(?:mixed|transition_only)-(?:low|high)-B[123]", trial_id) or type(trial["attempt"]) is not int:
            raise ValueError("unexpected trial")
        label = "e2e-" + trial_id.replace("_", "-") + "-a" + str(trial["attempt"])
        if revised:
            expected = "v2-" + label.removeprefix("e2e-")
            if trial.get("session_id") != expected or trial.get("reliability_v2") is not True or agents[0]["grade"] != "accepted":
                raise ValueError("unexpected revised trial")
            label = "e2e-" + expected
        rows = read(task / (label+"-relay/journal.jsonl"), lines=True)
        failed = [row for row in rows if row.get("type") == "divergence" and row.get("index") == REQUEST]
        if len(failed)!=1 or f"input[{INPUT}]" not in failed[0].get("fields", []):
            raise ValueError("unexpected divergence")
        actual = [r for r in failed[0]["request_components"]["tool_results"] if r["call_id_sha256"] == key]
        completed = native(work / (label+"-client/native-tools.jsonl"),cmd)
        if not completed or len(actual)!=1:
            raise ValueError("unbound failed action")
        if revised and (rows[-1].get("outbound_post_attempts") != 0 or
                        failed[0].get("reason") != "request_signature_mismatch" or
                        agents[0]["relay"]["categories"].get("residual_signature_mismatch_fields") !=
                        {f"input[{INPUT}]": 1, "tool_results": 1}):
            raise ValueError("unexpected revised failure evidence")
        failures += 1
        raw_hashes.add(completed["output_sha256"])
        wire_hashes.add(actual[0]["output_sha256"])
        exits[completed["exit_code"]] += 1
        verified["same_cli_output"] += completed["output_sha256"] == original_native["output_sha256"]
        verified["same_wire_output"] += actual[0]["output_sha256"] == receipt[0]["output_sha256"]
        verified["same_wire_status"] += actual[0]["status"] == receipt[0]["status"]
    report.update(failures=failures, distinct_failed_cli_outputs=len(raw_hashes),
                  distinct_failed_wire_outputs=len(wire_hashes), failed_action_exit_counts=dict(exits),
                  comparisons=dict(verified))
    if revised:
        if failures != len(selected) or len(raw_hashes) != 1 or len(wire_hashes) != 1:
            raise ValueError("incomplete revised evidence")
        report.update(trials=sorted(selected), failed_native_sha256=next(iter(raw_hashes)),
                      failed_model_result_sha256=next(iter(wire_hashes)))
    if (len(raw_hashes)==len(wire_hashes)==1 and entry is not None and header and out.isascii()
            and report["original_body_matches_full_cli"]):
        def confirms(body):
            from benchmark_gnu_stream_order import _operands, compare_gnu_order, diagnostic_kind, restore_gnu_order
            error = out.splitlines(keepends=True)[15]
            report["original_diagnostic"] = {
                "declared_operand_kind": diagnostic_kind(error, _operands(cmd)) or "unrecognized",
                "missing_path": "No such file or directory" in error, "denied": "Permission denied" in error,
                "ascii_quoted": "'" in error, "unicode_quoted": "‘" in error}
            projection = compare_gnu_order(cmd, out, body)
            report["typed_order_proved"] = bool(projection and restore_gnu_order(cmd,*projection) == body)
            val = value[:header.end()] + body
            if isinstance(entry.output,list):
                val=[{**entry.output[0],"text":val}]
            item={"type":"function_call_output","call_id":call["call_id"],"output":val}
            check=tool_result_evidence(canonical_tool_output(item,call,workspace),call)
            from benchmark_e2e_gnu_result import project_gnu_results, restore_gnu_item
            report["typed_item_projection_verified"] = False
            for variant in ({}, {"id": "<client-result>"}):
                full_item = {**item, **variant}
                request = {"input": [{"role": "user", "content": ""}] * (INPUT-1) + [call, full_item]}
                projected = project_gnu_results(request, workspace, original, exchanges, REQUEST, INSTANCE, stamp)
                if projected is not None:
                    projected_request, (detail,) = projected
                    _, _, actual, middle, recorded = restore_gnu_item(INSTANCE, stamp, entry, detail, workspace)
                    report["typed_item_projection_verified"] = (
                        actual == body and middle == recorded == out and
                        practical_request(projected_request, workspace)[0]["input"][INPUT] == ex["request"]["input"][INPUT])
                    break
            return check["output_sha256"] in wire_hashes and check["status"] == receipt[0]["status"]
        target = bytes.fromhex(next(iter(raw_hashes)))
        report["bounded_comparison"] = revised_changes(out, cmd, target, confirms) if revised else changes(out, target, confirms)
    return report


if __name__ == "__main__":
    try:
        if sys.argv[1:] not in ([], ["--scope-stamps"], ["--revised"]):
            raise ValueError("unknown diagnostic scope")
        print(json.dumps(scope_stamps() if sys.argv[1:] == ["--scope-stamps"]
                         else inspect(revised=sys.argv[1:] == ["--revised"]), sort_keys=True))
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError) as e:
        print(json.dumps({"ok": False, "error_type": type(e).__name__}))
        sys.exit(1)
