"""Collect strictly signed patch success output from the first receiving qualification request."""
import re

from benchmark_budget import encode_request
from benchmark_e2e_patch_timing import CALL_FIELDS, _direct, parse_patch_display
from benchmark_practical_match import practical_request
from benchmark_result_match import tool_result_evidence
from benchmark_tool_result_evidence import MAX_ENTRIES, MAX_FILE_BYTES, _message_texts, _sealed_calls, _storable, _text
from restricted_hook import digest


class PatchCapture:
    def __init__(self, exchanges):
        self.calls = {}
        self.first_receipts = {}
        self.size = self.count = 0
        for index, exchange in enumerate(exchanges):
            for row in exchange["request_components"]["tool_results"]:
                self.first_receipts.setdefault(row["call_id_sha256"], index)
            for key, call in _sealed_calls(exchange).items():
                if _direct(call):
                    if key in self.calls:
                        raise ValueError("ambiguous patch call in qualification tape")
                    self.calls[key] = (index, call)

    def observe(self, request, workspace, exchange, index):
        # The relay calls this only after all request comparisons and a complete delivery.
        inputs = request.get("input")
        if not isinstance(inputs, list) or self.count >= MAX_ENTRIES:
            return []
        expected = {r["call_id_sha256"]: r for r in exchange["request_components"]["tool_results"]}
        bound, details = {}, []
        for pos, item in enumerate(inputs):
            if not isinstance(item.get("call_id"), str):
                continue
            key = digest(item["call_id"])
            if key not in self.calls or self.first_receipts.get(key) != index:
                continue
            issued, call = self.calls[key]
            if issued >= index:
                continue
            if _direct(item) and {k: item[k] for k in CALL_FIELDS if k in item} == call:
                bound[key] = call
                continue
            if key not in bound or item.get("type") != "custom_tool_call_output":
                continue
            value = item.get("output")
            display = parse_patch_display(call, value, workspace)
            if (not display or not _storable(value)
                    or not all(re.fullmatch(r"[AMD] [A-Za-z0-9_./+ -]{1,512}", line) for line in display.lines)
                    or any(s in _text(value) for s in _message_texts(request))):
                continue
            # Check the actual received item AND a safe form reconstructible from the
            # tape. Omit all raw item IDs and passthrough metadata from the witness.
            safe = {"type": item["type"], "call_id": call["call_id"], "output": value}
            if "id" in item:
                safe["id"] = "<client-result>"
            target = exchange["request"]["input"][pos]
            receipt = tool_result_evidence(safe, call)
            # Follow-up 07's signed component classifies this text wrapper as
            # unknown. Its exact bytes, parsed success grammar and the independent
            # qualification file-change receipt provide the additional evidence.
            if (receipt != expected[key] or receipt["status"] not in {"unknown", "executed_success"}
                    or any(practical_request({"input": [call, variant]}, workspace)[0]["input"][-1] != target
                           for variant in (item, safe))):
                continue
            result = {"call_id_sha256": key, "model_index": issued, "exchange_index": index,
                      "input_index": pos, "request_sha256": exchange["request"]["sha256"],
                      "item_sha256": target, "result_receipt": receipt, "output": value, "has_result_id": "id" in item}
            size = len(encode_request(result)) + 1
            if self.size + size <= MAX_FILE_BYTES - 512 and self.count < MAX_ENTRIES:
                details.append(result)
                self.size += size
                self.count += 1
        return details
