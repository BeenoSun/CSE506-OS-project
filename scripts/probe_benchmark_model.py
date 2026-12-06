#!/usr/bin/python3
"""Check the configured API project's visibility of the exact Follow-up 07 model."""
import ctypes
import http.client
import json
import os
import pwd
import resource
import ssl
import stat
import sys


MODEL = "gpt-6.2-sol"
HOST = "api.openai.com"
PATH = "/v1/models/" + MODEL
LIMIT = 16384
ERROR_CODES = {
    "model_not_found", "invalid_api_key", "insufficient_permissions", "insufficient_quota",
    "organization_verification_required", "rate_limit_exceeded", "access_denied",
}


def open_key():
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    parent = os.open("/etc/cse506", flags | os.O_DIRECTORY)
    try:
        info = os.fstat(parent)
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("credential_directory")
        fd = os.open("openai-api-key", flags | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or not 1 <= info.st_size <= 4096):
            raise ValueError("credential_file")
        # Drop root before reading a single credential byte or opening a socket.
        account = pwd.getpwnam("nobody")
        os.setgroups([])
        os.setresgid(account.pw_gid, account.pw_gid, account.pw_gid)
        os.setresuid(account.pw_uid, account.pw_uid, account.pw_uid)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if ctypes.CDLL(None).prctl(4, 0, 0, 0, 0):  # PR_SET_DUMPABLE
            raise ValueError("credential_isolation")
        key = stream.read(4097)
        if len(key) != info.st_size or any(byte < 33 or byte > 126 for byte in key):
            raise ValueError("credential_format")
        return key


def probe(key, result):
    connection = http.client.HTTPSConnection(
        HOST, timeout=20, context=ssl.create_default_context(cafile="/etc/ssl/certs/ca-certificates.crt"))
    try:
        result["metadata_get_attempts"] = 1
        connection.request("GET", PATH, headers={"Authorization": b"Bearer " + key})
        response = connection.getresponse()
        result["http_status"] = response.status
        body = response.read(LIMIT + 1)
        if len(body) > LIMIT:
            return "metadata_response_too_large"
        try:
            parsed = json.loads(body)
        except (ValueError, UnicodeError):
            parsed = None
        if response.status == 200:
            if isinstance(parsed, dict) and parsed.get("object") == "model" and parsed.get("id") == MODEL:
                return "model_visible"
            return "metadata_response_mismatch"
        error = parsed.get("error") if isinstance(parsed, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, str) and code in ERROR_CODES:
            result["provider_error_code"] = code
        return {401: "credential_rejected", 403: "access_denied", 404: "model_not_visible",
                429: "rate_or_quota_limit"}.get(response.status, "metadata_http_error")
    finally:
        connection.close()


def main():
    result = {"model": MODEL, "endpoint": "https://" + HOST + PATH,
              "metadata_get_attempts": 0, "responses_post_attempts": 0, "inference_tested": False}
    try:
        key = open_key()
    except (KeyError, OSError, ValueError):
        result["outcome"] = "credential_setup_failed"
    else:
        try:
            result["outcome"] = probe(key, result)
        except (OSError, ValueError, http.client.HTTPException):
            result["outcome"] = "metadata_transport_error"
    print(json.dumps(result, sort_keys=True))
    return 0 if result["outcome"] == "model_visible" else 1


if __name__ == "__main__":
    sys.exit(main())
