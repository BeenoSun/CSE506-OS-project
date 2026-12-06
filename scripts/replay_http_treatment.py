"""Represent the two optional Codex 0.169.0 SSE safety-treatment HTTP headers."""
import hashlib
import json
import re

ENABLED = "x-codex-safety-buffering-enabled"
FASTER_MODEL = "x-codex-safety-buffering-faster-model"
# Only these model names (and the distinct empty header) are publishable.
SUPPORTED_MODELS = frozenset(("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6.1-terra",
                              "gpt-6-sol", "gpt-6-astra", "gpt-5.4", "gpt-5.4-mini"))
TREATMENT_ISSUES = frozenset(("private_scope_required", "unsafe_or_unrepresentable",
                              "treatment_capture_unavailable"))
_PRIVATE_MODEL = re.compile(r"[a-z][a-z0-9]{0,15}(?:[-._][a-z0-9]{1,16}){0,10}", re.ASCII)
_CREDENTIAL_WORD = re.compile(
    r"auth|bearer|cookie|credential|password|passwd|secret|token|privatekey|apikey|accesskey|session"
)
_TOKEN_PREFIXES = ("sk-", "sk_", "pk-", "pk_", "ghp_", "gho_", "ghr_", "ghu_", "ghs_",
                   "github_pat_", "hf_", "xox", "akia", "asia", "eyj", "ssh-", "pat-")


def _private_model(model):
    if not isinstance(model, str) or len(model) > 80 or not _PRIVATE_MODEL.fullmatch(model):
        return False
    parts = re.split(r"[-._]", model)
    if (model.startswith(_TOKEN_PREFIXES) or _CREDENTIAL_WORD.search("".join(parts))
            or {"account", "key", "ssh", "jwt"} & set(parts)):
        return False
    # Exclude common opaque identifiers, including UUIDs, rather than retaining
    # a high-entropy routing capability as though it were a human-readable name.
    compact = "".join(parts)
    return not (re.search(r"[a-f0-9]{12,}|[0-9]{9,}", compact)
                or any(len(part) >= 10 and sum(c.isdigit() for c in part) >= 3 for part in parts))


class UnsupportedTreatment(ValueError):
    def __init__(self, issue):
        super().__init__("unsupported HTTP safety treatment")
        self.issue = issue


def validate_treatment(value, *, private_controls=False):
    if not isinstance(value, dict) or set(value) != {"enabled_header_present", "faster_model"}:
        return False
    enabled = value["enabled_header_present"]
    model = value["faster_model"]
    if type(enabled) is not bool or (not enabled and model is None):
        return False
    if model is None:
        return True
    return isinstance(model, str) and (model == "" or model in SUPPORTED_MODELS or
                                       private_controls and _private_model(model))


def private_treatment(value):
    return validate_treatment(value, private_controls=True) and not validate_treatment(value)


def read_treatment(response, *, private_controls=False):
    # The native treatment parser uses presence, even for a wire value of "false".
    enabled = response.getheader(ENABLED) is not None
    # Native HeaderMap::get returns the first physical field. HTTPResponse's
    # getheader comma-joins duplicates, changing the model selection.
    model = next((v for k, v in response.headers.items() if k.lower() == FASTER_MODEL), None)
    if not enabled and model is None:
        return None
    value = {"enabled_header_present": enabled, "faster_model": model}
    if not validate_treatment(value, private_controls=private_controls):
        issue = "private_scope_required" if private_treatment(value) else "unsafe_or_unrepresentable"
        raise UnsupportedTreatment(issue)
    return value


def treatment_digest(treatment):
    return hashlib.sha256(json.dumps(treatment, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
