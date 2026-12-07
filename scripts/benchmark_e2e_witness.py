"""Freeze authenticated native patch displays from independent pre-comparison EEVDF qualifications."""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from benchmark_e2e_design import compositions
from benchmark_e2e_grade import METHOD, frozen_reference
from benchmark_e2e_patch_timing import parse_patch_display
from benchmark_native_fidelity import _native_evidence
from benchmark_practical_match import practical_request
from benchmark_result_match import canonical_tool_output, tool_result_evidence
from benchmark_tape import INSTANCE, PRACTICAL_PROFILE, read_tape_with_digest
from benchmark_tool_result_evidence import SealedToolResult, _sealed_calls, _storable
from replay_tape import _private_pairs
from restricted_hook import digest
from verify_real_demo import read_jsonl, require


LIMIT = 1024 * 1024
HASH = re.compile("[a-f0-9]{64}")
SESSION = re.compile(r"qualify-patches-(?:mixed|complement|single-[a-zA-Z0-9-]+)-a[1-9][0-9]?")
FIELDS = {"model_index", "exchange_index", "input_index", "call_id_sha256", "request_sha256", "item_sha256",
          "result_receipt", "output", "has_result_id"}


def _bytes(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=True, allow_nan=False).encode()


def verify_captured_result(detail, exchanges, workspace):
    """Reconstruct the exact signed item and receipt from observed bytes and the actual sealed model decision."""
    require(isinstance(detail, dict) and set(detail) == FIELDS, "unexpected qualified observation schema")
    model, exchange, position = (detail[k] for k in ("model_index", "exchange_index", "input_index"))
    require(all(type(i) is int for i in (model, exchange, position)) and 0 <= model < exchange < len(exchanges)
            and type(detail["has_result_id"]) is bool, "invalid qualified result position")
    key = detail["call_id_sha256"]
    require(isinstance(key, str) and HASH.fullmatch(key), "invalid qualified call identifier")
    call = _sealed_calls(exchanges[model]).get(key)
    value = detail["output"]
    display = parse_patch_display(call, value, workspace)
    require(display is not None and _storable(value)
            and all(re.fullmatch(r"[AMD] [A-Za-z0-9_./+ -]{1,512}", line) for line in display.lines),
            "qualified observation is not a reviewed native patch success")
    ex = exchanges[exchange]
    item = {"type": "custom_tool_call_output", "call_id": call["call_id"], "output": value}
    if detail["has_result_id"]:
        item["id"] = "<client-result>"
    signature, _ = practical_request({"input": [call, item]}, workspace)
    component = tool_result_evidence(canonical_tool_output(item, call, workspace), call)
    require(0 <= position < len(ex["request"]["input"])
            and ex["request"]["input"][position] == signature["input"][-1] == detail["item_sha256"]
            and ex["request"]["sha256"] == detail["request_sha256"] and component == detail["result_receipt"]
            and component["call_id_sha256"] == key and component["status"] in ("unknown", "executed_success")
            and [r for r in ex["request_components"]["tool_results"] if r["call_id_sha256"] == key] == [component],
            "qualified patch bytes differ from the frozen receiving request")
    require(not any(r["call_id_sha256"] == key for intermediate in exchanges[:exchange]
                    for r in intermediate["request_components"]["tool_results"]), "not the first receiving request")
    return key, SealedToolResult(model, call, exchange, detail["request_sha256"], digest(value), value)


def _private_file(fd):
    info = os.fstat(fd)
    require(info.st_uid == 0 and stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) in (0o400, 0o600)
            and info.st_nlink == 1 and 0 < info.st_size <= LIMIT
            and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY, "invalid private witness artifact")
    raw = os.pread(fd, info.st_size + 1, 0)
    require(len(raw) == info.st_size, "witness artifact changed while reading")
    return raw


@contextmanager
def _open(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        yield fd
    finally:
        os.close(fd)


def _root_directory(path):
    info = path.lstat()
    require(path == path.resolve(strict=True) and info.st_uid == 0 and stat.S_ISDIR(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o700, "private witness directory identity differs")


def load_witness_fd(fd, *, instance, tape_sha256, exchanges, workspace):
    archive = json.loads(_private_file(fd), object_pairs_hook=_private_pairs)
    require(set(archive) == {"schema", "source", "instance", "recording_sha256", "verification_sha256",
                             "grade_sha256", "observations"} and archive["schema"] == 1
            and archive["instance"] == instance and archive["recording_sha256"] == tape_sha256
            and SESSION.fullmatch(archive["source"]) and HASH.fullmatch(archive["verification_sha256"])
            and HASH.fullmatch(archive["grade_sha256"]), "witness archive differs from qualified recording")
    data = archive["observations"]
    require(isinstance(data, list) and 1 <= len(data) <= 128, "invalid number of qualified observations")
    results = {}
    for entry in data:
        key, value = verify_captured_result(entry, exchanges, workspace)
        require(key not in results, "duplicate qualified observation")
        results[key] = value
    return results


def _frozen_ids():
    d = compositions()
    return d["tool_only"] + d["transition_only"]


def _manifest(directory):
    _root_directory(directory)
    with _open(directory / "manifest.json") as fd:
        manifest = json.loads(_private_file(fd), object_pairs_hook=_private_pairs)
    require(manifest["schema"] == 1 and sorted(manifest["instances"]) == sorted(_frozen_ids())
            and HASH.fullmatch(manifest["qualification_sha256"]), "incomplete frozen qualification manifest")
    required = {"manifest.json"}
    for instance, row in manifest["instances"].items():
        if "archive_sha256" in row:
            require(type(row["entries"]) is int and 0 < row["entries"] <= 128 and HASH.fullmatch(row["archive_sha256"]),
                    "invalid frozen witness coverage")
            required.add(instance + ".json")
        else:
            require(type(row["entries"]) is int and row["entries"] == 0, "missing frozen witness artifact")
    require(set(os.listdir(directory)) == required, "incomplete frozen qualification directory")
    return manifest


@contextmanager
def open_frozen_witness(directory, instance, expected_tape):
    """Open the fixed independently qualified artifact as an inherited FD, or yield None for known absence."""
    if directory is None:
        yield None
        return
    manifest = _manifest(Path(directory))
    info = manifest["instances"][instance]
    require(info["recording_sha256"] == expected_tape, "frozen witness recording differs")
    if info["entries"] == 0:
        yield None
        return
    with _open(Path(directory) / (instance + ".json")) as fd:
        require(sha256(_private_file(fd)).hexdigest() == info["archive_sha256"], "frozen witness was modified")
        yield fd


def _save(directory, name, value):
    raw = _bytes(value)
    require(len(raw) <= LIMIT, "witness archive exceeds bound")
    with (directory / name).open("xb") as f:
        os.fchmod(f.fileno(), 0o400)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    return sha256(raw).hexdigest()


def _read_evidence(path):
    with _open(path) as fd:
        raw = _private_file(fd)
    return json.loads(raw, object_pairs_hook=_private_pairs), sha256(raw).hexdigest()


def _qualified_source(paths, source, digest_expected, row, cpus):
    name = "e2e-" + source.name
    proof, proof_hash = _read_evidence(source / (paths.instance + "-verification.json"))
    grade, grade_hash = _read_evidence(source / (paths.instance + "-grade.json"))
    require(row.get("recording_sha256") == proof["recording_sha256"] == grade["recording_sha256"] == digest_expected
            and proof["instance_id"] == grade["instance_id"] == paths.instance
            and proof["ok"] is True and proof["matching_patch"] is True and proof["replay_outbound_requests"] == 0
            and proof["evaluated_policy"] == 0 and proof["evaluated_workload_cpus"] == cpus
            and grade["evaluation_session"] == name and grade["status"] == "accepted" and grade["grade_method"] == METHOD
            and grade["patch_sha256"] == row["patch_sha256"] and grade["grading_tests_rerun"] is False,
            "qualification lacks matching independent native and grade receipts")
    history = read_jsonl(paths.task / (name + "-relay/journal.jsonl"))
    require(history[0]["mode"] == "replay" and history[0]["instance"] == paths.instance
            and history[0].get("capture_patch_originals") is True
            and not history[0].get("qualified_patch_witnesses")
            and history[-1]["type"] == "summary" and history[-1]["ok"] is True
            and history[-1]["outbound_post_attempts"] == 0, "not a completed qualification-only relay")
    exchanges, stamp = read_tape_with_digest(paths.tape, paths.instance, workflow_profile=PRACTICAL_PROFILE)
    require(stamp == digest_expected and len(history) == len(exchanges) + 2, "qualification recording changed")
    eval_config = dict(policy=0, cpus=tuple(cpus), service_cpu=proof["evaluated_service_cpu"])
    actors = []
    for session, allocation in (("record", None), (name, eval_config)):
        native, _ = _read_evidence(paths.task / (session + "-client.json"))
        _, actions = _native_evidence(exchanges, paths.work / (session + "-client/hooks.jsonl"), native,
                                      evaluation=allocation)
        actors.append({a["call_id_sha256"]: a for a in actions if a["actual_kind"] == "file_change"
                       and a["kind"] == "direct_patch" and a["status"] == "completed"})
    entries, found = [], set()
    for index, journal in enumerate(history[1:-1]):
        require(journal["type"] == "exchange" and journal["index"] == index, "incomplete qualification journal")
        for detail in journal.get("patch_capture_observations", []):
            require(detail["exchange_index"] == index, "wrong qualification receiving exchange")
            key, evidence = verify_captured_result(detail, exchanges, paths.workspace)
            effects = parse_patch_display(evidence.call, evidence.output, paths.workspace).effects
            require(key not in found and all(key in actions and actions[key]["model_index"] == evidence.model_index
                    and all(actions[key][k] == v for k, v in effects.items()) for actions in actors),
                    "qualified patch display lacks both matching native completions")
            found.add(key)
            entries.append(detail)
    return {"schema": 1, "source": source.name, "instance": paths.instance, "recording_sha256": stamp,
            "verification_sha256": proof_hash, "grade_sha256": grade_hash, "observations": entries}


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def freeze_witnesses(runner, qualifications, frozen_directory):
    """Persist one complete manifest before comparative work. Reopening requires the same B1 source receipts."""
    target = Path(frozen_directory)
    _root_directory(target.parent)
    require(os.geteuid() == 0 and 1 <= len(qualifications) <= 12, "invalid qualification batch")
    instances = _frozen_ids()
    sources = {k: [] for k in instances}
    inputs = []
    for directory, trial in qualifications:
        directory = Path(directory)
        _root_directory(directory)
        require(directory.parent == target.parent and SESSION.fullmatch(directory.name)
                and directory.name == re.sub("[^A-Za-z0-9-]", "-", trial["trial_id"]) + "-a" + str(trial["attempt"])
                and trial["policy"] == "B1" and trial["workers"] == 0
                and len(set(trial["workload_cpus"])) == len(trial["workload_cpus"]) == 2
                and trial.get("capture_patch_originals") is True,
                "only prospective two-core EEVDF qualifications can supply witnesses")
        inputs.append([directory.name, digest(trial)])
        agents = trial["agents"]
        require(len({a["instance_id"] for a in agents}) == len(agents), "duplicate native qualification slot")
        for agent in agents:
            key = agent["instance_id"]
            require(key in sources and len(sources[key]) < 2, "unexpected or repeated qualification")
            eligible = (not trial.get("infrastructure_error") and trial.get("observer", {}).get("ok") is True
                        and trial.get("policy_evidence", {}).get("cleanup_ok") is True and agent.get("ok") is True
                        and agent.get("replay_ok") is True and agent.get("grade_ok") is True
                        and agent.get("grade") == "accepted")
            sources[key].append((directory, agent, trial["workload_cpus"], eligible))
    require(all(sources.values()), "all ten original recordings must be covered by qualification")
    source_hash = digest(inputs)
    if target.exists():
        previous = _manifest(target)
        require(previous["qualification_sha256"] == source_hash, "qualification sources changed after freeze")
        for instance in instances:
            stamp, _ = frozen_reference(instance)
            with open_frozen_witness(target, instance, stamp):
                pass
        return _screen(previous)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".patch-qualification-") as scratch:
        stage = Path(scratch) / "publish"
        stage.mkdir(mode=0o700)
        manifest = {"schema": 1, "qualification_sha256": source_hash, "instances": {}}
        for instance in instances:
            stamp, _ = frozen_reference(instance)
            status = {"recording_sha256": stamp, "entries": 0, "eligible_qualification": False}
            for source, agent, cpus, eligible in sources[instance]:
                if eligible:
                    status["eligible_qualification"] = True
                    archive = _qualified_source(runner.prepare(instance), source, stamp, agent, cpus)
                    if archive["observations"]:
                        status["entries"] = len(archive["observations"])
                        status["archive_sha256"] = _save(stage, instance + ".json", archive)
                    break
            manifest["instances"][instance] = status
        _save(stage, "manifest.json", manifest)
        _sync(stage)
        stage.rename(target)
        _sync(target.parent)
    return _screen(manifest)


def _screen(manifest):
    return {"schema": 1, "frozen": True, "instances": {
        k: {"entries": row["entries"], "eligible_qualification": row["eligible_qualification"]}
        for k, row in manifest["instances"].items()}}
