"""Represent the two optional Codex 0.169.0 SSE safety-treatment HTTP headers."""
import hashlib
import json

ENABLED = "x-codex-safety-buffering-enabled"
FASTER_MODEL = "x-codex-safety-buffering-faster-model"
# Fixed, public model identifiers. An unknown routing value cannot be safely
# stored as an arbitrary string or silently substituted with a different model.
SUPPORTED_MODELS = frozenset(("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6.1-terra",
                              "gpt-6-sol", "gpt-6-astra", "gpt-5.4", "gpt-5.4-mini"))


def validate_treatment(value):
    if not isinstance(value, dict) or set(value) != {"enabled_header_present", "faster_model"}:
        return False
    enabled = value["enabled_header_present"]
    model = value["faster_model"]
    return (type(enabled) is bool and (model is None or isinstance(model, str) and model in SUPPORTED_MODELS)
            and (enabled or model is not None))


def read_treatment(response):
    # The native treatment parser uses presence, even for a wire value of "false".
    enabled = response.getheader(ENABLED) is not None
    model = response.getheader(FASTER_MODEL)
    if not enabled and model is None:
        return None
    value = {"enabled_header_present": enabled, "faster_model": model}
    if not validate_treatment(value):
        raise ValueError("unsupported HTTP safety treatment")
    return value


def treatment_digest(treatment):
    return hashlib.sha256(json.dumps(treatment, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
