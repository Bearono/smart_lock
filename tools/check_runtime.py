"""Reject startup/runtime diagnostics even when the HTTP probes are healthy."""

import re
import sys

# Match Gunicorn, nginx and Python log levels, never HTTP status codes or request text.
DIAGNOSTIC = re.compile(
    r"\[(?:warn(?:ing)?|error|crit(?:ical)?|alert|emerg|fatal)\]"
    r"|(?:^|\s)(?:WARNING|ERROR|CRITICAL):"
    r"|\b\w+Warning:|Traceback \(most recent call last\):",
    re.IGNORECASE,
)


def check_runtime(logs):
    if not logs.strip():
        raise ValueError("No service logs captured")
    lines = [i for i, line in enumerate(logs.splitlines(), 1) if DIAGNOSTIC.search(line)]
    if lines:
        # Do not copy arbitrary application log payloads to CI annotations.
        raise ValueError(f"Unexpected service diagnostics on log lines {lines[:10]}")


if __name__ == "__main__":
    check_runtime(sys.stdin.read())
