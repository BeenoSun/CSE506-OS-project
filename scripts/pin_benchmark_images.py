#!/usr/bin/env python3
"""Resolve the prospective SWE-bench images using public Docker Hub tag metadata."""

import concurrent.futures
import datetime
import http.client
import json
from pathlib import Path
import re
import tempfile


EVIDENCE = Path(__file__).resolve().parents[1] / "docs" / "evidence"
CANDIDATES = EVIDENCE / "followup07-candidates.json"
PINS = EVIDENCE / "followup07-grader-pins.json"
HOST = "hub.docker.com"
IMAGE = re.compile(r"(swebench/sweb\.eval\.x86_64\.[a-z0-9_-]+):latest")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


def resolve(candidate):
    match = IMAGE.fullmatch(candidate["image"])
    if not match:
        raise ValueError(f"unexpected image for {candidate['instance_id']}")
    repo = match.group(1)
    connection = http.client.HTTPSConnection(HOST, timeout=25)
    try:
        connection.request("GET", f"/v2/repositories/{repo}/tags/latest",
                           headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"{repo}: Docker Hub HTTP {response.status}")
        data = response.read(262145)
    finally:
        connection.close()
    if len(data) > 262144:
        raise ValueError(f"{repo}: oversized tag metadata")
    tag = json.loads(data)
    matches = [item for item in tag["images"] if item["os"] == "linux"
               and item["architecture"] == "amd64" and not item.get("variant")]
    if tag["name"] != "latest" or len(matches) != 1:
        raise ValueError(f"{repo}: expected one linux/amd64 image for latest")
    image = matches[0]
    if (not DIGEST.fullmatch(tag["digest"]) or not DIGEST.fullmatch(image["digest"])
            or type(image["size"]) is not int or image["size"] <= 0):
        raise ValueError(f"{repo}: invalid digest or image size")
    return dict(instance_id=candidate["instance_id"], base_commit=candidate["base_commit"],
                repository=repo, index_digest=tag["digest"], platform_manifest_digest=image["digest"],
                compressed_size_bytes=image["size"])


def main():
    inventory = json.loads(CANDIDATES.read_text())
    pins = json.loads(PINS.read_text())
    if pins["dataset"] != dict(repository=inventory["dataset"], revision=inventory["revision"],
                               split=inventory["split"]):
        raise ValueError("candidate and grading inventory dataset revisions disagree")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(resolve, inventory["candidates"]))
    by_id = {row["instance_id"]: row for row in rows}
    if len(by_id) != len(rows) or any(by_id.get(row["instance_id"]) != row for row in pins["instances"]):
        raise ValueError("published image pins changed or candidate IDs are duplicated")
    if rows != pins["instances"]:
        pins.update(scope="Public image pins for the prospective SWE-bench Lite sample",
                    checked_at_utc=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    instances=rows)
        with tempfile.NamedTemporaryFile(mode="w", dir=PINS.parent, delete=False) as fresh:
            json.dump(pins, fresh, indent=2)
            fresh.write("\n")
        path = Path(fresh.name)
        path.chmod(0o644)
        path.replace(PINS)
    print(f"Verified {len(rows)} published linux/amd64 image pins using public tag metadata")


if __name__ == "__main__":
    main()
