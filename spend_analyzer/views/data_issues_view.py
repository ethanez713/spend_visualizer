"""Conflicts: settle what the Sheets and the app disagree on, and read what went wrong.

The sync never picks a side. Each conflict stays here until the household does, and the
next run carries the choice into the Sheets that still exist.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

import data_issues
import manual_edits
import sheet_conflicts
import ui
from budget_table import known_categories
from config_io import DATA_ROOT, Budget
from sheet_merge.report import PROBLEM_WORDS
from ui.bar import Bar
from viz import category_name, plural
from views._widgets import all_raw_records, save_and_rerun

ROOT = DATA_ROOT


def _damaged() -> list[str]:
    data = ROOT / "spend_analyzer" / "data"
    return data_issues.damaged([
        Path(manual_edits.edits_path()), ROOT / "sheet_exports" / "manifest.jsonl",
        *(data / name for name in ("budget_ledger.csv", "legacy_ledger.csv", "legacy_goals.json",
                                   "hidden_rules.json", "settings.json", "corrections.jsonl"))])


def count() -> int:
    """What waits for the household: conflicts to settle and issues not yet marked as seen."""
    try:
        conflicts = len(sheet_conflicts.unsettled(ROOT))
    except sheet_conflicts.DamagedFile:
        conflicts = 1
    return conflicts + len(data_issues.unseen(ROOT)) + len(_damaged())


def render(df: pd.DataFrame, budget: Budget, bar: Bar) -> None:
    bar.title("Conflicts")
    with st.container(key="content"):
        try:
            conflicts = sheet_conflicts.unsettled(ROOT)
            left_alone = sheet_conflicts.problems(ROOT)
        except sheet_conflicts.DamagedFile as problem:
            ui.attention("The list of conflicts is damaged", f"{problem}. Run the pipeline again to write it afresh, or restore it from the "
                         "data repo's history.", tone="bad")
            conflicts, left_alone = [], []
        issues, damaged = data_issues.unseen(ROOT), _damaged()
        if not count():
            ui.attention("Nothing to settle", "The app and the Sheets agree, and the last runs went through.")
        if conflicts:
            _conflicts(conflicts, known_categories(budget, df["budget_cat"].dropna().unique()))
        if damaged:
            _damaged_files(damaged)
        if issues:
            _issues(issues)
        if left_alone:
            _left_alone(left_alone)


def _damaged_files(damaged: list[str]) -> None:
    with ui.panel("di_damaged", "Damaged files", plural(len(damaged), "file")):
        for text in damaged:
            ui.note(text, "bad")


def _issues(issues: list[dict]) -> None:
    with ui.panel("di_issues", "From the last runs", plural(len(issues), "message")) as panel:
        if panel.tools.button("Mark as seen", key="di_seen"):
            save_and_rerun(lambda: data_issues.mark_seen(ROOT), "Marked as seen.")
        ui.table("di_issue_rows", [ui.col("at", "Date", 96), ui.col("text", "What happened", None, min=240, wrap=True)],
                 [{"id": str(i), "c": {"at": issue["at"][:10], "text": issue["text"]}} for i, issue in enumerate(issues)], label="From the last runs", rh=30)


def _conflicts(conflicts: list[dict], known: list[str]) -> None:
    problem = manual_edits.status()
    with ui.panel("di_conflicts", "The Sheets and the app disagree", plural(len(conflicts), "conflict")):
        if problem:
            ui.note(f"Settling is not available: {problem}", "bad")
        event = ui.table("di_table", [
            ui.col("name", "Charge", None, min=130), ui.col("amount", "Amount", 78, "r"), ui.col("date", "Date", 88), ui.col("about", "About", 150, wrap=True),
            ui.col("x", "Use", None, min=262, kind="acts", sort=False, wrap=True),
            ui.col("other", "Another line", 140, kind="select", options=known, labels={"": "Choose", **{c: category_name(c) for c in known}}, sort=False)],
            [_line(c, known, off=bool(problem)) for c in conflicts], label="Conflicts to settle", rh=40)
    ui.note("Nothing changes until you choose. The next run writes the choice into the Sheets that still exist.")
    if event and event["type"] in ("act", "edit"):
        conflict = next(c for c in conflicts if str(c["id"]) == event["id"])
        value = sheet_conflicts.choices(conflict, known)[int(event["act"])][0] if event["type"] == "act" else event["value"]
        _settle(conflict, value)


def _line(conflict: dict, known: list[str], *, off: bool) -> dict:
    row = conflict.get("row") or {}
    bulk = conflict["kind"] == "mass_deletion"
    name = str(conflict["title"] if bulk else row.get("description") or "Unknown row")
    if bulk:
        about = f"{len(conflict['values'])} of {conflict['total']} rows were deleted at once"
    elif conflict["kind"] == "unknown_category":
        about = f"{conflict['title']} says {conflict['value']}, which is not a budget line"
    else:
        about = "Note" if conflict["field"] == "note" else "Budget line"
    return {"id": str(conflict["id"]), "name": name, "c": {
        "name": ui.cell(name, bold=True), "amount": str(row.get("amount") or ""), "date": str(row.get("date") or ""), "about": ui.cell(about, tone="muted"),
        "x": [{"id": str(i), "v": label, "off": off} for i, (_, label) in enumerate(sheet_conflicts.choices(conflict, known))],
        "other": None if off or bulk or conflict["field"] != "category" else ""}}


def _settle(conflict: dict, value: str | None) -> None:
    records = {record["transaction_id"]: record for record in all_raw_records()}
    save_and_rerun(lambda: sheet_conflicts.settle(ROOT, conflict, value, records), "Settled.")


def _left_alone(problems: list[dict]) -> None:
    with ui.panel("di_left", "Sheet edits that could not be carried over", plural(len(problems), "edit")):
        ui.table("di_left_rows", [ui.col("sheet", "Sheet", 200), ui.col("date", "Date", 92), ui.col("amount", "Amount", 86, "r"), ui.col("text", "Description", None, min=150), ui.col("why", "Why", None, min=200)],
                 [{"id": str(i), "c": {"sheet": p["title"], "date": p["date"], "amount": str(p["amount"]), "text": p["description"], "why": PROBLEM_WORDS[p["kind"]]}} for i, p in enumerate(problems)],
                 label="Edits not carried over", maxh=320)
    ui.note("The app keeps its own value for these. Make the change here if you still want it.")
