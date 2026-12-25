"""Settling the conflicts the Sheet sync raised.

A decision is a line in ``sheet_sync/settled.jsonl`` holding the whole conflict, so the values
not chosen stay on record. The next sync takes what the Sheets show as dealt with and carries
the app's value into the Sheets that still exist.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import budget_edits
from private_files import write_private
from sheet_merge.conflicts import sheet_values
from sheet_merge.model import EXCLUDED

KEEP = None
NOT_IN_BUDGET = "Not in the budget"


class DamagedFile(ValueError):
    pass


def read_jsonl(path: Path) -> list[dict]:
    """The file's records; a missing file has none. A line that is not one is never skipped."""
    if not path.is_file():
        return []
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            row = None
        if not isinstance(row, dict):
            raise DamagedFile(f"{path} line {number} is unreadable")
        rows.append(row)
    return rows


def dumps(rows: list[dict]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)


def _settled_path(root: Path) -> Path:
    return Path(root) / "sheet_sync" / "settled.jsonl"


def raised(root: Path) -> list[dict]:
    """Every conflict of the last sync, settled since or not."""
    return read_jsonl(Path(root) / "sheet_sync" / "conflicts.jsonl")


def settled(root: Path) -> list[tuple[dict, str | None]]:
    """The last sync's conflicts that have a decision, with the value chosen."""
    chosen = {row["id"]: row["value"] for row in read_jsonl(_settled_path(root))}
    return [(conflict, chosen[conflict["id"]]) for conflict in raised(root)
            if conflict.get("id") in chosen]


def unsettled(root: Path) -> list[dict]:
    decided = {row["id"] for row in read_jsonl(_settled_path(root))}
    return [conflict for conflict in raised(root) if conflict.get("id") not in decided]


def problems(root: Path) -> list[dict]:
    return read_jsonl(Path(root) / "sheet_sync" / "problems.jsonl")


def choices(conflict: dict, known: list[str]) -> list[tuple[str | None, str]]:
    """``[(value, label)]``, the app's own value first. ``KEEP`` changes nothing in the app."""
    if conflict["kind"] == "mass_deletion":
        return [(KEEP, "Keep them all in the budget"),
                (EXCLUDED, f"Take all {len(conflict['values'])} out of the budget")]
    note = conflict["field"] == "note"
    app = conflict.get("app")
    if conflict["row_id"].startswith("added:"):
        keep = "Leave the row out"
    elif app:
        keep = f"Keep the app's: {show(app)}"
    else:
        keep = "Leave the app without a note" if note else "Leave the app as it is"
    offered: list[tuple[str | None, str]] = [(KEEP, keep)]
    where: dict[str, list[str]] = {}
    for cell in sheet_values(conflict):
        gone = " (deleted)" if cell["file_id"] in conflict.get("deleted", ()) else ""
        where.setdefault(cell["value"], []).append(f"{cell['title'] or cell['file_id']}{gone}")
    for value, sheets in where.items():
        # An empty note cannot be recorded as an edit, and an unknown category has no budget line.
        usable = value if note else value == EXCLUDED or value in known
        if usable and value != app:
            verb = "" if value == EXCLUDED else "Use "
            offered.append((value, f"{verb}{show(value)}, from {' and '.join(sheets)}"))
    return offered


def show(value: str | None) -> str:
    if value == EXCLUDED:
        return NOT_IN_BUDGET
    return value or "blank"


def settle(root: Path, conflict: dict, value: str | None, records: dict[str, dict],
           log: str | None = None) -> None:
    """Record the decision, first as the app's own edit and then as settled: stopped between
    the two, the conflict is raised again instead of being lost. Raises ValueError when a
    transaction is not in the archive."""
    intents = []
    if value is not KEEP and value != conflict.get("app"):
        for txn in conflict["txns"]:
            if txn not in records:
                raise ValueError("The transaction is not in the archive. Reload data and retry.")
            chosen = ({"note": value} if conflict["field"] == "note"
                      else {"exclude": True} if value == EXCLUDED else {"category": value})
            intents.append(budget_edits.build_edit(records[txn], scope="transaction", **chosen))
    budget_edits.append_edits(intents, log)
    path = _settled_path(root)
    decision = {"id": conflict["id"], "value": value, "conflict": conflict,
                "settled_at": datetime.now().isoformat(timespec="seconds")}
    write_private(path, dumps([*read_jsonl(path), decision]))
