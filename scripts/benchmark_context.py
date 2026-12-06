"""Compare the native benchmark environment item without changing the model request."""
from datetime import date
from functools import lru_cache
import hashlib
import heapq
import json
import os
from pathlib import Path
import re
from xml.etree import ElementTree
from xml.parsers import expat


FORMAT = "benchmark_environment_v1"
RAW = "benchmark_environment_exact"
PARTIAL = "benchmark_environment_diagnostics"
START_TAG = re.compile(rb"""<(?:"[^"]*"|'[^']*'|[^<>'"])*>""")
CONTAINERS = {
    ("environment_context",),
    ("environment_context", "filesystem"),
    ("environment_context", "filesystem", "workspace_roots"),
    ("environment_context", "permission_profile"),
    ("environment_context", "filesystem", "permission_profile"),
}
PROFILES = {path for path in CONTAINERS if path[-1] == "permission_profile"}
FILESYSTEMS = {(*path, "file_system") for path in PROFILES}
ENTRIES = {(*path, "entry") for path in FILESYSTEMS}
CONTAINERS |= FILESYSTEMS | ENTRIES
PATHS = {("environment_context", "cwd"), ("environment_context", "filesystem", "workspace_roots", "root")}
PATHS |= {(*path, "path") for path in ENTRIES}


@lru_cache(maxsize=1)
def _zone_aliases():
    # IANA's Link declarations cover the full zone history. Equal offsets or
    # a machine's mutable /etc/localtime symlink do not establish an alias.
    try:
        with Path("/usr/share/zoneinfo/tzdata.zi").open(encoding="utf-8") as source:
            aliases = {}
            for line in source:
                fields = line.split()
                if len(fields) == 3 and fields[0] in ("L", "Link"):
                    aliases[fields[2]] = fields[1]
            return aliases
    except OSError:
        return {}


def _grant(entry, workspace):
    if (entry.tag != "entry" or set(entry.attrib) != {"access"} or entry.get("access") not in {"read", "write", "none"}
            or len(entry) != 1 or entry[0].tag != "path" or entry[0].attrib or len(entry[0])):
        return None
    path = entry[0].text or ""
    if (not path.startswith("/") or path.startswith("//") or os.path.normpath(path) != path
            or any(ch in path for ch in "*?[]")):
        return None
    # The coordinator passes the trusted workspace separately from the request.
    # check_workspace verifies that exact directory before starting the client.
    # The relay identity cannot always traverse its private parent itself.
    try:
        resolved = os.path.realpath(path, strict=True)
        info = os.stat(resolved)
        identity = (info.st_dev, info.st_ino)
    except PermissionError:
        resolved = path if path == workspace else None
        identity = None
    except OSError:
        resolved = identity = None
    return path, resolved, identity, entry.get("access")


def _grant_order(paths, values):
    # For each overlapping pair, keep the original order. Select the smallest
    # remaining canonical entry whenever no earlier overlapping entry blocks it.
    successors = [[] for _ in paths]
    pending = [0] * len(paths)
    keys = [json.dumps(value, ensure_ascii=False, separators=(",", ":")) for value in values]
    for i, (left, resolved_left, identity_left, access) in enumerate(paths):
        for j in range(i + 1, len(paths)):
            right, resolved_right, identity_right, other_access = paths[j]
            # Equal-access rules commute even through aliases. For different
            # rights require both lexical and resolved paths to be disjoint.
            if access == other_access:
                continue
            if (resolved_left is None or resolved_right is None
                    or identity_left is not None and identity_left == identity_right
                    or os.path.commonpath((left, right)) in (left, right)
                    or os.path.commonpath((resolved_left, resolved_right)) in (resolved_left, resolved_right)):
                successors[i].append(j)
                pending[j] += 1
    ready = [(keys[i], i) for i, count in enumerate(pending) if count == 0]
    heapq.heapify(ready)
    result = []
    while ready:
        _, i = heapq.heappop(ready)
        result.append(values[i])
        for j in successors[i]:
            pending[j] -= 1
            if pending[j] == 0:
                heapq.heappush(ready, (keys[j], j))
    return result


def _order_entries(node, children, workspace):
    # An unknown rule or a special root may overlap every path. It separates
    # independent ranges. Larger rule sets retain their original order.
    if len(children) > 128:
        return children
    result = []
    paths = []
    for index, entry in enumerate(node):
        path = _grant(entry, workspace)
        if path is not None:
            paths.append(path)
        else:
            result.extend(_grant_order(paths, children[index - len(paths):index]))
            result.append(children[index])
            paths = []
    result.extend(_grant_order(paths, children[len(children) - len(paths):]))
    return result


def _element_ranges(root, raw):
    """Get exact UTF-8 byte ranges for subtrees that the native schema does not describe."""
    parser = expat.ParserCreate()
    nodes = iter(root.iter())
    stack = []
    ranges = {}

    def start(tag, attributes):
        offset = parser.CurrentByteIndex
        opener = START_TAG.match(raw, offset)
        if opener is None:
            raise ValueError
        stack.append((next(nodes), offset, opener.end() if raw[opener.end()-2:opener.end()] == b"/>" else None))

    def end(tag):
        node, offset, stop = stack.pop()
        if stop is None:
            stop = raw.index(b">", parser.CurrentByteIndex) + 1
        ranges[node] = offset, stop

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.Parse(raw, True)
    return ranges


def _node(node, ancestors, workspace, raw, ranges, mixed, depth=0, managed=False):
    if depth > 32:
        raise ValueError
    location = (*ancestors, node.tag)
    text = node.text or ""
    children = []
    if location in CONTAINERS and not text.strip():
        text = ""
    if len(node):
        mixed_text = text.strip() or any((child.tail or "").strip() for child in node)
        if location not in CONTAINERS or mixed_text:
            if mixed_text or any(len(el) and ((el.text or "").strip() or any((c.tail or "").strip() for c in el))
                                 for el in node.iter()):
                mixed.append(True)
            start, end = ranges[node]
            return [node.tag, [], ["exact-xml", raw[start:end].decode()], []]
        if location in PROFILES:
            managed = node.attrib == {"type": "managed"}
        children = [_node(child, location, workspace, raw, ranges, mixed, depth + 1, managed) for child in node]
        if managed and location in FILESYSTEMS and node.attrib == {"type": "restricted"}:
            children = _order_entries(node, children, workspace)
        text = ""
    elif location == ("environment_context", "current_date") and not node.attrib and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        date.fromisoformat(text)
        text = ["run-date"]
    elif location == ("environment_context", "timezone"):
        text = _zone_aliases().get(text, text) if not node.attrib else text
    elif location in PATHS and workspace and (text == workspace or text.startswith(workspace + "/")):
        text = ["workspace", text[len(workspace):]]
    elif location[:-1] in ENTRIES and location[-1] == "path" and workspace and Path(workspace).name == "workspace":
        client = Path(workspace).parent / "active-client"
        for relative in ("tool-usage", "home/.codex/skills"):
            if text == str(client / relative):
                text = ["benchmark-client", relative]
                break
    return [node.tag, sorted([k, v] for k, v in node.attrib.items()), text, children]


def _text(text, workspace):
    if not isinstance(text, str) or not text.lstrip().startswith("<") or "<environment_context" not in text:
        return text
    if not re.match(r"\s*<environment_context(?:\s|>)", text):
        # Native requests can carry text about an environment item. Preserve it
        # as ordinary text except when unsupported XML markup precedes the root.
        return {RAW: text} if text.lstrip().startswith(("<!", "<?")) else text
    if (len(text) > 128 * 1024 or "<!" in text or "<?" in text
            or re.search(r"\s(?:xmlns(?:\s*=|:)|xml:)", text)):
        return {RAW: text}
    try:
        root = ElementTree.fromstring(text)
        raw = text.encode("utf-8")
        ranges = _element_ranges(root, raw)
        mixed = []
        projected = _node(root, (), workspace, raw, ranges, mixed)
        return {RAW: text, PARTIAL: projected} if mixed else {FORMAT: projected}
    except (ElementTree.ParseError, expat.ExpatError, ValueError, OSError, RecursionError):
        return {RAW: text}


def canonical_environment(item, workspace):
    """Return the comparison form of a standalone user context, retaining all other data."""
    if (not isinstance(item, dict) or item.get("role") != "user" or item.get("type", "message") != "message"
            or "content" not in item):
        return item
    workspace = str(workspace).rstrip("/") if workspace else ""
    content = item["content"]
    if isinstance(content, list):
        normalized = [{**part, "text": _text(part["text"], workspace)} if isinstance(part, dict)
                      and part.get("type") in ("input_text", "text") and "text" in part else part for part in content]
    else:
        normalized = _text(content, workspace)
    return {**item, "content": normalized} if normalized != content else item


def environment_components(item):
    """Return fixed diagnostic labels with digests only, alongside the full item signature."""
    content = item.get("content") if isinstance(item, dict) else None
    parts = [part.get("text") for part in content if isinstance(part, dict)] if isinstance(content, list) else [content]
    fields = {}
    labels = {"cwd": "cwd", "shell": "shell", "current_date": "date", "timezone": "timezone",
              "workspace_roots": "workspace_roots", "permission_profile": "permissions"}

    def collect(node):
        tag, attrs, text, children = node
        if tag in ("environment_context", "filesystem"):
            fields.setdefault("other", []).append([tag, attrs, text, [child[0] for child in children]])
            for child in children:
                collect(child)
        else:
            fields.setdefault(labels.get(tag, "other"), []).append(node)

    for part in parts:
        if isinstance(part, dict) and (FORMAT in part or PARTIAL in part):
            collect(part[FORMAT] if FORMAT in part else part[PARTIAL])
        elif isinstance(part, dict) and RAW in part:
            fields.setdefault("other", []).append(["exact-environment", part[RAW]])
    return {name: hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
            for name, value in fields.items()}
