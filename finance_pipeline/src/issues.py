"""The data problems of a run, collected from its tools and repeated at the end.

A tool appends ``{"text", "on_page"?}`` lines to the file named in ``SPEND_DATA_ISSUES``.
Those the analyzer does not already list by itself (``on_page``) are kept in
``<data root>/logs/data_issues.json`` until the household marks them as seen there. The data
repo ignores ``logs/``, so two computers' lists never collide in a pull.
"""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ISSUES_ENV = "SPEND_DATA_ISSUES"


def add(text: str) -> None:
    path = os.environ.get(ISSUES_ENV)
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"text": text}, ensure_ascii=False) + "\n")


@contextmanager
def collected(data_root: Path) -> Iterator[None]:
    """Gather every issue reported inside the block, also when it is cut short."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "issues.jsonl"
        before = os.environ.get(ISSUES_ENV)
        os.environ[ISSUES_ENV] = str(path)
        try:
            yield
        finally:
            if before is None:
                del os.environ[ISSUES_ENV]
            else:
                os.environ[ISSUES_ENV] = before
            _conclude(data_root, _read(path))


def _read(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    found = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.strip():
            try:
                found.append(json.loads(line))
            except json.JSONDecodeError:
                found.append({"text": line})
    return found


def _conclude(data_root: Path, issues: list[dict]) -> None:
    if not issues:
        return
    print(f"\n━━━ ⚠ data issues ({len(issues)}) ━━━")
    for issue in issues:
        print(f"  ⚠ {issue['text']}")
    kept = _unseen(data_root)
    now = datetime.now().isoformat(timespec="seconds")
    for issue in issues:
        if not issue.get("on_page"):
            kept = [old for old in kept if old["text"] != issue["text"]]
            kept.append({"at": now, "text": issue["text"]})
    _write(_kept_in(data_root), kept)


def _kept_in(data_root: Path) -> Path:
    return data_root / "logs" / "data_issues.json"


def _unseen(data_root: Path) -> list[dict]:
    path = _kept_in(data_root)
    if not path.is_file():
        return []
    try:
        return [{"at": issue["at"], "text": issue["text"]}
                for issue in json.loads(path.read_text(encoding="utf-8"))]
    except (ValueError, KeyError, TypeError):
        return [{"at": "", "text": f"{path} was damaged; issues from earlier runs may be lost."}]


def _write(path: Path, issues: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(issues, ensure_ascii=False, indent=1) + "\n")
    os.replace(name, path)
