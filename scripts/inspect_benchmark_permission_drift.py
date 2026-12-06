"""Read-only proof against the two sealed permission digests of the first native-tools pilot."""
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import stat
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark_tape import read_tape
from benchmark_practical_match import component_differences


ROOT = Path("/var/lib/cse506-followup07/protocols/native-tools-v3")
INSTANCE = "matplotlib__matplotlib-23987"
TASK = ROOT / "tasks" / INSTANCE
HELPER = re.compile(rb"(?<![A-Za-z0-9])codex-arg0[A-Za-z0-9]{6}(?![A-Za-z0-9])")
RELATIVE_HELPERS = Path("home/.codex/tmp/arg0-linux")
CODEX = Path("/opt/cse506-offline/bin/codex")


def read_private(path, limit, uid=None):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        st = os.fstat(stream.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit or
                (uid is not None and (st.st_uid != uid or stat.S_IMODE(st.st_mode) != 0o600))):
            raise ValueError
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def policy_digest(node):
    return hashlib.sha256(json.dumps([node], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def role(entry):
    if (not isinstance(entry, list) or len(entry) != 4 or entry[0] != "entry" or not entry[3]
            or len(entry[3]) != 1 or len(entry[3][0]) != 4):
        return "unknown_rule"
    kind, _, text, _ = entry[3][0]
    if kind == "special":
        return "special"
    if kind != "path":
        return "unknown_rule"
    if text == ["workspace", ""]:
        return "workspace"
    if isinstance(text, list) and text and text[0] == "workspace":
        return "workspace_descendant"
    if isinstance(text, list) and text and text[0] == "benchmark-client":
        return "client_runtime"
    if text == "/opt/cse506-offline/bin/codex":
        return "codex"
    return "other_path"


def inspect_nodes(nodes, saved, actual):
    """Only order varies. Identical permissions must explain both digests for a positive finding."""
    report = {"candidate_layouts": len(nodes), "record_matched": False, "replay_matched": False,
              "same_rules_modulo_order": False}
    for node in nodes:
        if (not isinstance(node, list) or len(node) != 4 or node[0] != "permission_profile" or
                len(node[3]) != 1 or node[3][0][0] != "file_system" or len(node[3][0]) != 4):
            continue
        fs = node[3][0]
        entries = fs[3]
        if not (1 <= len(entries) <= 8):
            continue
        roles = [role(entry) for entry in entries]
        found = {}
        for order in itertools.permutations(range(len(entries))):
            reordered = [*node[:3], [[*fs[:3], [entries[i] for i in order]]]]
            candidate = policy_digest(reordered)
            for arm, target in (("record", saved), ("replay", actual)):
                if candidate == target:
                    found[arm] = order
                    report[arm + "_matched"] = True
            if len(found) == 2:
                first, second = found["record"], found["replay"]
                report.update(same_rules_modulo_order=True, entry_count=len(entries),
                              record_order=[roles[i] for i in first], replay_order=[roles[i] for i in second])
                return report
    return report


def baseline_nodes():
    # Reconstructed directly from the v3 launcher’s three explicit file-system rules.
    def rule(access, kind, value):
        return ["entry", [["access", access]], "", [[kind, [], value, []]]]

    entries = [rule("read", "path", str(CODEX)), rule("write", "path", ["workspace", ""]),
               rule("read", "special", ":minimal")]
    filesystem = ["file_system", [["type", "restricted"]], "", entries]
    return [["permission_profile", [["type", "managed"]], "", [filesystem]]]


def arg0_profile(nodes, basename, active_client):
    if not isinstance(basename, str) or not HELPER.fullmatch(os.fsencode(basename)):
        raise ValueError("invalid native helper basename")
    value = str(active_client / RELATIVE_HELPERS / basename)
    read = ["entry", [["access", "read"]], "", [["path", [], value, []]]]
    result = []
    for node in nodes:
        filesystem, = node[3]
        result.append([*node[:3], [[*filesystem[:3], [*filesystem[3], read]]]])
    return result


def observed_helper_names(client_dir, uid):
    """Scan the retained client only. Refuse incomplete input as negative evidence."""
    names = set()
    report = {"complete": False, "regular_files": 0, "bytes": 0}
    if client_dir.resolve(strict=True) != client_dir or client_dir.stat().st_uid != uid:
        return names, report
    complete = True

    def onerror(error):
        raise error

    try:
        for _, directories, filenames, fd in os.fwalk(client_dir, onerror=onerror, follow_symlinks=False):
            for directory in list(directories):
                info = os.stat(directory, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode):
                    directories.remove(directory)
                elif info.st_uid != uid:
                    return names, report
                elif HELPER.fullmatch(os.fsencode(directory)):
                    names.add(directory)
            for name in filenames:
                original = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(original.st_mode):
                    continue
                if (original.st_uid != uid or original.st_nlink != 1 or original.st_size > 8 << 20 or
                        report["bytes"] + original.st_size > 32 << 20 or report["regular_files"] >= 2048):
                    complete = False
                    continue
                flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
                with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
                    opened = os.fstat(stream.fileno())
                    if ((opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) !=
                            (original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns)):
                        return names, report
                    data = stream.read(original.st_size + 1)
                    if len(data) != original.st_size or os.fstat(stream.fileno()).st_mtime_ns != opened.st_mtime_ns:
                        return names, report
                names.update(match.decode("ascii") for match in HELPER.findall(data))
                names.update(match.decode("ascii") for match in HELPER.findall(os.fsencode(name)))
                report["regular_files"] += 1
                report["bytes"] += len(data)
            if len(names) > 16:
                return names, report
    except OSError:
        return names, report
    report["complete"] = complete
    return names, report


def verified_alias(client, name, uid):
    folder = client / RELATIVE_HELPERS / name
    if not folder.exists() or folder.resolve() != folder:
        return False
    for entry in (folder, folder.parent):
        info = entry.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
            return False
    if {p.name for p in folder.iterdir()} != {".lock", "apply_patch", "applypatch", "codex-linux-sandbox"}:
        return False
    lock = (folder / ".lock").lstat()
    if not stat.S_ISREG(lock.st_mode) or lock.st_uid != uid or stat.S_IMODE(lock.st_mode) != 0o600:
        return False
    for name in ("apply_patch", "applypatch", "codex-linux-sandbox"):
        path = folder / name
        if not path.is_symlink() or path.lstat().st_uid != uid or path.resolve(strict=True) != CODEX.resolve(strict=True):
            return False
    return True


def sealed_digests(task):
    record = read_tape(task / "record-relay/tape.json", INSTANCE, workflow_profile="native-tools-v3")
    rows = [json.loads(line) for line in read_private(task / "replay-relay/journal.jsonl", 8 << 20).splitlines()]
    failed, = [r for r in rows if r.get("type") == "divergence" and r.get("index") == 0
               and r.get("reason") == "request_signature_mismatch"]
    seen = failed["request_components"]
    original = record[0]["request_components"]
    saved, = [v["fields"]["permissions"] for v in original["environment"] if v["index"] == 2]
    actual, = [v["fields"]["permissions"] for v in seen["environment"] if v["index"] == 2]
    isolated = (set(failed["fields"]) == {"input[2]", "environment.permissions"}
                and component_differences(seen, original) == ["environment.permissions"])
    names = set()
    for exchange in record:
        names.update(name.decode("ascii") for name in
                     HELPER.findall(json.dumps(exchange, ensure_ascii=False).encode("utf-8")))
    names.update(name.decode("ascii") for name in HELPER.findall(read_private(task / "record-relay/journal.jsonl", 32 << 20)))
    if len(names) > 16:
        raise ValueError("too many historical helper candidates")
    return saved, actual, isolated, names


def recapture_evidence(task_dir=TASK):
    """Historical diagnosis only. A fresh launcher control and budget gate are independent prerequisites."""
    task = Path(task_dir)
    if task != TASK or task.resolve(strict=True) != TASK:
        raise ValueError("unexpected historical task")
    saved, actual, isolated, record_relay_names = sealed_digests(task)
    observed = {}
    reports = {}
    work = task / "work"
    for arm in ("record", "replay"):
        observed[arm], reports[arm] = observed_helper_names(work / (arm + "-client"), 1000)
    complete = all(report["complete"] for report in reports.values())
    nodes = baseline_nodes()
    baseline = inspect_nodes(nodes, saved, actual)
    original_recovered = baseline["record_matched"]
    replay_verified = False
    for name in observed["record"] | observed["replay"] | record_relay_names:
        proposal = arg0_profile(nodes, name, work / "active-client")
        found = inspect_nodes(proposal, saved, actual)
        original_recovered |= found["record_matched"]
        if (found["replay_matched"] and name in observed["replay"] and
                verified_alias(work / "replay-client", name, 1000)):
            replay_verified = True
    eligible = bool(isolated and complete and replay_verified and not original_recovered and not observed["record"]
                    and not baseline["replay_matched"])
    return {"applicable": eligible, "retained_replay_helper_matches_permissions": replay_verified,
            "retained_original_helper_recoverable": original_recovered, "complete_client_evidence_scan": complete,
            "original_other_components_match": isolated, "record_observed_helper_names": len(observed["record"]),
            "record_relay_observed_helper_names": len(record_relay_names),
            "replay_observed_helper_names": len(observed["replay"]), "client_scans": reports, "hosted_requests": 0}


def main(candidate_file):
    folder = candidate_file.parent
    if (folder.parent != Path("/tmp") or folder.resolve() != folder or not folder.name.startswith("cse506-") or
            folder.stat().st_uid != 1000 or stat.S_IMODE(folder.stat().st_mode) != 0o700):
        raise ValueError
    data = json.loads(read_private(candidate_file, 100000, 1000))
    nodes = data.get("policy_nodes")
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 24:
        raise ValueError
    saved, actual, _, _ = sealed_digests(TASK)
    report = inspect_nodes(nodes, saved, actual)
    # Enumerate installed comparator variants separately from the permission
    # proof. A filesystem timestamp alone cannot attest a historical process.
    arm_hashes = {}
    for mode in ("record", "replay"):
        cutoff = (TASK / (mode + "-relay") / "ready.json").stat().st_mtime_ns
        variants = set()
        for folder in ROOT.glob("runtime-*"):
            source = folder / "benchmark_context.py"
            if source.is_file() and source.stat().st_mtime_ns <= cutoff:
                variants.add(hashlib.sha256(source.read_bytes()).digest())
        arm_hashes[mode] = variants
    report.update(status="complete", record_eligible_source_versions=len(arm_hashes["record"]),
                  replay_eligible_source_versions=len(arm_hashes["replay"]),
                  same_available_source_hashes=arm_hashes["record"] == arm_hashes["replay"],
                  hosted_requests=0)
    return report


if __name__ == "__main__":
    try:
        if len(sys.argv) > 2:
            raise ValueError
        report = main(Path(sys.argv[1])) if len(sys.argv) == 2 else recapture_evidence()
        print(json.dumps(report, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError):
        print(json.dumps({"status": "unavailable"}))
        raise SystemExit(1)
