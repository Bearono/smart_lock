"""Validation shared by HTTP clients. No network I/O or global client settings."""

import json
import re
from urllib.parse import urlsplit


def service_origin(value, *, https_only=True):
    """Validate the entire configured origin before appending a command path."""
    invalid = "Expected an HTTPS origin" if https_only else "Expected an HTTP(S) origin"
    if not isinstance(value, str) or re.search(r"[\s\x00-\x1f\x7f\\?#%]", value):
        raise ValueError(invalid)
    parts = urlsplit(value)
    if (
        parts.scheme not in ("https", "http")
        or (https_only and parts.scheme != "https")
        or not parts.hostname
        or parts.username is not None
        or parts.netloc.endswith(":")
        or parts.path not in ("", "/")
        or parts.port == 0
    ):
        raise ValueError(invalid)
    return parts


def read_limited(response, limit):
    """Bound the decoded stream even when Content-Length is missing or compressed."""
    data = bytearray()
    for chunk in response.iter_content(chunk_size=min(16384, limit + 1)):
        if len(data) + len(chunk) > limit:
            raise ValueError("Device response too large")
        data.extend(chunk)
    return bytes(data)


def json_object(raw):
    try:
        value = json.loads(raw)
    except RecursionError as exc:
        raise ValueError("Device response nested too deeply") from exc
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value
