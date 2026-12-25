"""Data problems the household has to hear about, and the lines that must not be lost to them.

finance_pipeline names the file to report to in ``SPEND_DATA_ISSUES`` and repeats it all
at the end of its run.
"""
from __future__ import annotations

import json
import os
import sys

ISSUES_ENV = "SPEND_DATA_ISSUES"


def report(text: str) -> None:
    """Print one issue, and hand it to the pipeline that is running this tool, if any."""
    print(f"  ⚠ {text}", file=sys.stderr)
    path = os.environ.get(ISSUES_ENV)
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"text": text}, ensure_ascii=False) + "\n")


def set_aside(path: str, lines: list[bytes]) -> str:
    """Keep unreadable lines of the file at ``path`` in ``<path>.damaged``, because the next
    save writes only what was understood. Returns that path."""
    aside = path + ".damaged"
    kept = set()
    if os.path.isfile(aside):
        with open(aside, "rb") as handle:
            kept = set(handle.read().split(b"\n"))
    fd = os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "ab") as handle:
        for line in lines:
            if line not in kept:
                handle.write(line + b"\n")
    return aside
