"""Suggestions: adjudicate the category suggestions the pipeline raised but did not apply.

Every decision is an intent in the transformer's manual-edit log, so it is replayed
on every categorize run: accepting sets the suggested category, picking another is
a plain override, and keeping the current one is a dismissal of that suggestion.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

import manual_edits
import merchant_merge
import ui
from ui.bar import Bar
from viz import category_pair, money_cents, plural, rule_reason, short_day
from views._widgets import all_raw_records, open_fix, raw_record, save_and_rerun

_SOURCES = {"mechanical": "a rule", "llm": "the local model", "claude": "the Claude audit"}


def pending(df: pd.DataFrame) -> pd.DataFrame:
    """Rows carrying a suggestion, largest first. Never filtered by the bar:
    a suggestion outside the selected period still needs an answer."""
    if "review_pending" not in df.columns:
        return df.iloc[0:0]
    rows = df[df["review_pending"].fillna(False).astype(bool)]
    return rows.sort_values("abs_amount", ascending=False)


def render(df: pd.DataFrame, bar: Bar) -> None:
    bar.title("Suggestions")
    with st.container(key="content"):
        err = manual_edits.status()
        if err:
            ui.attention("Suggestions are not available", err, tone="bad")
            return
        rows = pending(df)
        if rows.empty:
            ui.attention("No suggestions", "One appears here when a rule or an audit disagrees with a charge's category.")
            return
        with ui.panel("suggestions", "Categories to settle", f"{plural(len(rows), 'charge')}, largest first"):
            event = ui.table("suggestions_table", [
                ui.col("name", "Shop", 130), ui.col("amount", "Amount", 76, "r"), ui.col("date", "Date", 60), ui.col("text", "Description", 108),
                ui.col("now", "Category", 134, wrap=True), ui.col("new", "Suggested", 134, wrap=True), ui.col("by", "By", 108), ui.col("why", "Why", None, min=130, wrap=True),
                ui.col("x", "", 276, "r", kind="acts", sort=False)],
                [_line(row, bar) for row in rows.to_dict("records")], label="Suggestions", rh=36)
        if event and event["type"] == "act":
            _act(rows[rows["transaction_id"].astype(str) == event["id"]].iloc[0], event["act"])


def _source(row) -> str:
    return _SOURCES.get(row["review_source"], row["review_source"] or "the pipeline")


def _line(row: dict, bar: Bar) -> dict:
    raw = raw_record(row["transaction_id"])
    gone = raw is None
    whole = bool(raw and (raw.get("merchant_entity_id") or raw.get("merchant_name")))
    why = rule_reason(row["review_reason"]) if row["review_reason"] else ""
    missing = "Not in the archive file. Reload and try again." if gone else ""
    return {"id": str(row["transaction_id"]), "name": str(row["merchant"]), "c": {
        "name": ui.cell(row["merchant"], bold=True), "amount": ui.cell(money_cents(row["display_amount"]), s=float(row["display_amount"])),
        "date": ui.cell(short_day(row["date_resolved"], bar.archive_end), s=row["date_resolved"]), "text": ui.cell(row["name"] or "", tone="muted"),
        "now": category_pair(row["pfc_primary"], row["pfc_detailed"]), "new": ui.cell(category_pair(row["review_primary"], row["review_detailed"]), tone="accent"),
        "by": _source(row), "why": ui.cell(why, tone="muted"),
        "x": [{"id": "one", "v": "Accept", "off": gone, "tip": missing}, {"id": "all", "v": "Accept for shop", "label": f"Accept for every charge from {row['merchant']}", "off": not whole, "tip": missing or ("Every charge from this shop, past and future" if whole else "The bank names no shop here")},
              {"id": "keep", "v": "Keep", "off": gone, "tip": missing}, {"id": "other", "v": "Other", "off": gone, "tip": missing}]}}


def _act(row, act: str) -> None:
    raw = raw_record(row["transaction_id"])
    if raw is None:
        st.toast("Not in the archive file. Reload and try again.")
    elif act == "other":
        open_fix(str(row["transaction_id"]))
    elif act == "keep":
        save_and_rerun(lambda: manual_edits.dismiss(raw, note=f"dismissed suggestion from {_source(row)}", source="ui-review"), "Kept as it is.")
    else:
        _decide(raw, "merchant" if act == "all" else "transaction", row["review_primary"], row["review_detailed"], f"accepted suggestion from {_source(row)}",
                f"{row['merchant']} is {category_pair(row['review_primary'], row['review_detailed'])}. Revoke it on Overrides.")


def _decide(raw: dict, scope: str, primary: str, detailed: str, note: str, done: str) -> None:
    sources = merchant_merge.representatives(raw, all_raw_records()) if scope == "merchant" else [raw]
    save_and_rerun(lambda: manual_edits.append(
        [manual_edits.build_edit(r, scope=scope, primary=primary, detailed=detailed, note=note,
                                 source="ui-review") for r in sources]), done)
