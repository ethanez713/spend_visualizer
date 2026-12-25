"""What a conflict is about, so that it is raised once and can be settled by the household."""
from __future__ import annotations

import json
import uuid
from collections.abc import Sequence, Set as AbstractSet

from sheet_merge.model import app_values


def sheet_values(conflict: dict) -> list[dict]:
    """``[{file_id, title, row_id, value}]`` for every Sheet cell the conflict names."""
    if "values" in conflict:
        return conflict["values"]
    return [{"file_id": conflict["file_id"], "title": conflict.get("title") or "",
             "row_id": conflict["row_id"], "value": conflict.get("sheet", conflict.get("value"))}]


def _subject(conflict: dict) -> str:
    return json.dumps([conflict["kind"], conflict["field"],
                       sorted([v["file_id"], v["row_id"], v["value"]] for v in sheet_values(conflict))])


def describe(conflicts: list[dict], *, rows: list[dict], overrides: dict[str, dict],
             gone: AbstractSet[str], prior: Sequence[dict], now: str) -> list[dict]:
    """The conflicts with all a person needs to settle them away from the Sheets: the
    transaction, what the app says, and which Sheets are deleted. One already raised keeps its
    ``id`` and date, and one that comes back after being settled gets new ones, so that a
    decision never answers a later question."""
    known = {_subject(conflict): conflict for conflict in prior if conflict.get("id")}
    facts = {(row["file_id"], row["row_id"]): row for row in rows}
    described = []
    for conflict in conflicts:
        values = sheet_values(conflict)
        found = [facts[key] for v in values if (key := (v["file_id"], v["row_id"])) in facts]
        txns = sorted({row["txn"] for row in found})
        before = known.get(_subject(conflict), {})
        entry = {**conflict, "id": before.get("id") or uuid.uuid4().hex[:12],
                 "raised_at": before.get("raised_at") or now, "txns": txns,
                 "deleted": sorted({v["file_id"] for v in values} & gone)}
        if found and "row" not in entry:
            entry["row"] = {name: found[0][name] for name in ("date", "amount", "description")}
        if len(txns) == 1 and "app" not in entry:
            entry["app"] = app_values(overrides.get(txns[0]))[conflict["field"]]
        described.append(entry)
    return described
