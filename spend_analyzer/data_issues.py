"""Data problems the household has to hear about: said by the tools, repeated by the pipeline
at the end of its run, and kept for the analyzer until the household has seen them."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ISSUES_ENV = "SPEND_DATA_ISSUES"


def report(text: str, *, on_page: bool = False) -> None:
    """Print one issue, and hand it to the pipeline that is running this tool, if any.
    ``on_page`` marks one the analyzer lists in full by itself, so it need not be kept."""
    print(f"  ⚠ {text}", file=sys.stderr)
    path = os.environ.get(ISSUES_ENV)
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"text": text, "on_page": on_page}, ensure_ascii=False) + "\n")


def _path(root: Path) -> Path:
    return Path(root) / "logs" / "data_issues.json"


def unseen(root: Path) -> list[dict]:
    """``[{"at", "text"}]`` as finance_pipeline left it; an unreadable file is an issue."""
    path = _path(root)
    if not path.is_file():
        return []
    try:
        return [{"at": str(issue["at"]), "text": str(issue["text"])}
                for issue in json.loads(path.read_text(encoding="utf-8"))]
    except (ValueError, KeyError, TypeError):
        return [{"at": "", "text": f"{path} is damaged, so earlier issues may be missing here."}]


def mark_seen(root: Path) -> None:
    _path(root).unlink(missing_ok=True)


def damaged(files: list[Path]) -> list[str]:
    """What the app cannot read of its own files, each of which it otherwise leaves out."""
    return [f"{path} is damaged ({problem}), so part of it is left out. Restore it from the data "
            "repo's history." for path in files if path.is_file() and (problem := _problem(path))]


def _problem(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".jsonl":
            for number, line in enumerate(text.split("\n"), 1):
                if line.strip():
                    try:
                        json.loads(line)
                    except ValueError:
                        return f"line {number}"
        elif path.suffix == ".json":
            json.loads(text)
        elif not text.strip():
            return "it is empty"
    except (OSError, ValueError):
        return "it cannot be read"
    return None
