"""Data issues: settle what the Sheets and the app disagree on, and read what went wrong.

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
from budget_table import known_categories
from config_io import DATA_ROOT, Budget
from sheet_merge.report import PROBLEM_WORDS
from viz import md_text, plural
from views._widgets import all_raw_records, save_and_rerun

ROOT = DATA_ROOT


def _damaged() -> list[str]:
    data = ROOT / "spend_analyzer" / "data"
    return data_issues.damaged([
        Path(manual_edits.edits_path()), ROOT / "sheet_exports" / "manifest.jsonl",
        *(data / name for name in ("budget_ledger.csv", "legacy_ledger.csv", "legacy_goals.json",
                                   "hidden_rules.json", "corrections.jsonl"))])


def count() -> int:
    """What waits for the household: conflicts to settle and issues not yet marked as seen."""
    try:
        conflicts = len(sheet_conflicts.unsettled(ROOT))
    except sheet_conflicts.DamagedFile:
        conflicts = 1
    return conflicts + len(data_issues.unseen(ROOT)) + len(_damaged())


def render(df: pd.DataFrame, budget: Budget) -> None:
    try:
        conflicts = sheet_conflicts.unsettled(ROOT)
        left_alone = sheet_conflicts.problems(ROOT)
    except sheet_conflicts.DamagedFile as problem:
        st.error(f"{problem}. Run the pipeline again to write it afresh, or restore it from the "
                 "data repo's history.")
        conflicts, left_alone = [], []
    issues, damaged = data_issues.unseen(ROOT), _damaged()
    if not (conflicts or left_alone or issues or damaged):
        st.info("No data issues.")
        return
    for text in damaged:
        st.error(md_text(text))
    if issues:
        _issues(issues)
    if conflicts:
        _conflicts(conflicts, known_categories(budget, df["budget_cat"].dropna().unique()))
    if left_alone:
        _left_alone(left_alone)


def _issues(issues: list[dict]) -> None:
    st.subheader("From the last runs")
    for issue in issues:
        st.warning(md_text(issue["text"]) + (f" ({issue['at'][:10]})" if issue["at"] else ""))
    if st.button("Mark as seen", key="di_seen"):
        save_and_rerun(lambda: data_issues.mark_seen(ROOT), "Marked as seen.")


def _conflicts(conflicts: list[dict], known: list[str]) -> None:
    st.subheader("Conflicts to settle")
    problem = manual_edits.status()
    if problem:
        st.caption(f"Settling is unavailable: {problem}")
    else:
        st.caption(f"{plural(len(conflicts), 'conflict')}. Nothing changes until you choose. The next "
                   "run writes your choice into the Sheets that still exist.")
    for conflict in conflicts:
        _card(conflict, known, disabled=bool(problem))


def _title(conflict: dict) -> str:
    if conflict["kind"] == "mass_deletion":
        return (f"**{md_text(conflict['title'])}** · {len(conflict['values'])} of "
                f"{conflict['total']} rows were deleted at once")
    row = conflict.get("row") or {}
    parts = [row.get("amount"), row.get("date"), "note" if conflict["field"] == "note" else ""]
    return " · ".join([f"**{md_text(row.get('description') or 'Unknown row')}**",
                       *(md_text(part) for part in parts if part)])


def _card(conflict: dict, known: list[str], *, disabled: bool) -> None:
    key = f"di_{conflict['id']}"
    with st.container(border=True):
        st.markdown(_title(conflict))
        if conflict["kind"] == "unknown_category":
            st.caption(f"{md_text(conflict['title'])} says “{md_text(conflict['value'])}”, which is "
                       "not a budget category.")
        for index, (value, label) in enumerate(sheet_conflicts.choices(conflict, known)):
            if st.button(md_text(label), key=f"{key}_{index}", disabled=disabled):
                _settle(conflict, value)
        if conflict["field"] == "category" and conflict["kind"] != "mass_deletion":
            other = st.selectbox("Another category", known, index=None, key=f"{key}_other",
                                 placeholder="Another category", label_visibility="collapsed",
                                 disabled=disabled)
            if other and st.button(f"Use {md_text(other)}", key=f"{key}_use_other", type="primary"):
                _settle(conflict, other)


def _settle(conflict: dict, value: str | None) -> None:
    records = {record["transaction_id"]: record for record in all_raw_records()}
    save_and_rerun(lambda: sheet_conflicts.settle(ROOT, conflict, value, records), "Settled.")


def _left_alone(problems: list[dict]) -> None:
    st.subheader("Sheet edits that could not be carried over")
    st.caption("The app keeps its own value for these. Make the change here if you still want it.")
    st.dataframe(pd.DataFrame([{
        "Sheet": problem["title"], "Date": problem["date"], "Amount": problem["amount"],
        "Description": problem["description"], "Why": PROBLEM_WORDS[problem["kind"]]}
        for problem in problems]), width="stretch", hide_index=True)
