"""Overrides: what the household decided, and the way to take it back.

Category overrides, budget edits and merchant merges are intents in the transformer's log.
Triage notes are the other kind of thing: a report-only queue that never changes a record.
"""
from __future__ import annotations

from pathlib import Path

import streamlit as st

import budget_edits
import corrections as corr
import manual_edits
import merchant_merge
import ui
from ui.bar import Bar
from ui.dialogs import close, dialog
from viz import category_name, category_pair, money_cents, plural, sanitize_for_csv
from views._widgets import all_raw_records, raw_record, save_and_rerun

_SCOPES = {"transaction": "one charge", "merchant": "shop", "description": "phrase"}
_REVOKE = [{"id": "revoke", "v": "Revoke", "t": "bad"}]


def render(bar: Bar) -> None:
    bar.title("Overrides")
    find = bar.find("ov_find").strip().lower()
    with st.container(key="content"):
        err = manual_edits.status()
        if err:
            ui.attention("The edit log is not available", err, tone="bad")
        else:
            _overrides(find)
            _budget_edits(find)
            _merges(find)
        _triage_notes()


@st.cache_data(show_spinner=False)
def _affected(sig: tuple, edits_mtime: float) -> dict[str, int]:
    """Rows-covered count per intent (sig/mtime bust the cache on data change)."""
    return manual_edits.affected_counts(manual_edits.intents())


def _log_table(key: str, title: str, items: list[dict], what: str, describe, covers: dict[str, int], find: str, empty: str) -> None:
    rows = [{"id": e["id"], "name": _target(e) or "", "c": {
        "when": str(e["created_at"])[:16].replace("T", " "), "scope": _SCOPES.get(e["scope"], e["scope"]), "target": ui.cell(_target(e) or "", bold=True), "sets": describe(e),
        "n": f"{covers.get(e['id'], 0):,}", "note": ui.cell(e.get("note", ""), tone="muted"), "by": ui.cell(e.get("source", ""), tone="muted"), "x": _REVOKE}} for e in reversed(items)]
    shown = [r for r in rows if not find or find in " ".join([r["name"], str(r["c"]["sets"]), str(r["c"]["note"]["v"])]).lower()]
    with ui.panel(key, title, plural(len(rows), "edit") if len(shown) == len(rows) else f"{len(shown):,} of {len(rows):,}"):
        event = ui.table(f"{key}_rows", [ui.col("when", "When", 134), ui.col("scope", "Covers", 86), ui.col("target", "What", None, min=190), ui.col("sets", what, 210),
                                         ui.col("n", "Charges", 72, "r", tip="Charges it applies to today. None means the charge is not in the archive yet."), ui.col("note", "Note", None, min=110), ui.col("by", "From", 84),
                                         ui.col("x", "", 72, "r", kind="acts", sort=False)], shown, label=title, maxh=360, empty="No match" if rows else empty)
    if event and event["type"] == "act":
        save_and_rerun(lambda: manual_edits.revoke(event["id"]), "Revoked. The charges have their earlier value back.")


def _overrides(find: str) -> None:
    try:
        mtime = Path(manual_edits.edits_path()).stat().st_mtime
    except OSError:
        mtime = 0.0
    _log_table("ov_category", "Categories you set", manual_edits.intents(), "Category", lambda e: category_pair(e["set"]["primary"], e["set"]["detailed"]),
               _affected(manual_edits.archive_sig(), mtime), find, "None. Use Fix on a charge.")


def _outcome(edit: dict) -> str:
    chosen = edit["set"]
    if chosen.get("budget_category"):
        return category_name(chosen["budget_category"])
    return "Left out of budget" if chosen.get("exclude") else "Note only"


def _budget_edits(find: str) -> None:
    items = budget_edits.current()
    records = all_raw_records()
    covers = {**manual_edits.affected_counts([e for e in items if e["set"]], records),
              **manual_edits.affected_counts([e for e in items if not e["set"]], records)} if items else {}
    _log_table("ov_budget", "Budget lines you set", items, "Budget line", _outcome, covers, find, "None. Set one in Review, or from the Spending list.")


def _merges(find: str) -> None:
    entries = merchant_merge.live(merchant_merge.load_entries())
    names = {r["merchant_entity_id"]: r["merchant_name"] for r in all_raw_records() if r.get("merchant_entity_id") and r.get("merchant_name")} if entries else {}

    def called(merchant_id: str) -> str:
        return str(names.get(merchant_id, merchant_id))

    rows = [{"id": e["id"], "name": called(e["match"]["merchant_id"]), "c": {
        "one": ui.cell(called(e["match"]["merchant_id"]), bold=True), "is": "merged into" if "into" in e["set"] else "is not the same as",
        "two": e["set"]["name"] if "into" in e["set"] else called(e["set"]["distinct"]), "x": _REVOKE}} for e in reversed(entries)]
    rows = [r for r in rows if not find or find in f"{r['name']} {r['c']['two']}".lower()]
    with ui.panel("ov_merges", "Shops you merged", plural(len(entries), "decision")):
        event = ui.table("ov_merge_rows", [ui.col("one", "Shop", None, min=160), ui.col("is", "", 140), ui.col("two", "Other shop", None, min=160), ui.col("x", "", 72, "r", kind="acts", sort=False)],
                         rows, label="Shops merged", maxh=300, empty="No match" if entries else "None. Merchants lists possible duplicates.")
    if event and event["type"] == "act":
        save_and_rerun(lambda: manual_edits.revoke(event["id"]), "Revoked.")


def _target(it: dict) -> str:
    match = it["match"]
    if it["scope"] == "description":
        return f"description contains {match.get('description_contains')}"
    if match.get("transaction_id"):
        return _describe_transaction(match["transaction_id"])
    return ( (it.get("snapshot") or {}).get("merchant_name")
            or match.get("merchant_name_normalized")
            or match.get("merchant_entity_id"))


def _describe_transaction(transaction_id: str) -> str:
    """`Corner Cafe, $12.50, 2026-01-15` rather than an opaque Plaid id."""
    raw = raw_record(transaction_id)
    if raw is None:
        return transaction_id
    name = raw.get("merchant_name") or raw.get("name") or ""
    day = raw.get("authorized_date") or raw.get("date") or ""
    return f"{name}, {money_cents(float(raw.get('amount') or 0))}, {day}"


def _triage_notes() -> None:
    items = corr.load_corrections()
    upstream = sum(c["layer"] == "upstream" for c in items)
    with ui.panel("ov_notes", "Triage notes", f"{upstream:,} for the collector, {len(items) - upstream:,} for the taxonomy; they change nothing by themselves" if items else "") as panel:
        if items:
            report = corr.report_markdown(items)
            if panel.tools.button("Report", key="notes_report"):
                show_report()
            panel.tools.download_button("Markdown", report, file_name="corrections_report.md", mime="text/markdown", key="notes_md", type="tertiary", on_click="ignore")
            panel.tools.download_button("CSV", sanitize_for_csv(corr.to_dataframe(items)).to_csv(index=False), file_name="corrections.csv", mime="text/csv",
                                        key="notes_csv", type="tertiary", on_click="ignore")
            if panel.tools.button("Clear all", key="notes_clear", type="tertiary"):
                clear_notes()
        event = ui.table("ov_note_rows", [ui.col("when", "When", 134), ui.col("layer", "Fix in", 84), ui.col("what", "What", None, min=170), ui.col("diff", "Change", None, min=200), ui.col("note", "Note", None, min=110),
                                          ui.col("x", "", 72, "r", kind="acts", sort=False)],
                         [{"id": c["id"], "name": c["target"].get("label", ""), "c": {
                             "when": c["created_at"][:16], "layer": "collector" if c["layer"] == "upstream" else "taxonomy", "what": ui.cell(c["target"].get("label", ""), bold=True),
                             "diff": ", ".join(f"{k.replace('_', ' ')}: {c['original'].get(k) or 'none'} to {c['suggestion'][k]}" for k in c["changed_fields"]), "note": ui.cell(c.get("note", ""), tone="muted"),
                             "x": [{"id": "delete", "v": "Delete", "t": "bad"}]}} for c in items], label="Triage notes", maxh=300, empty="None")
    if event and event["type"] == "act":
        corr.delete_correction(event["id"])
        st.rerun()


@dialog("Triage report", width="large")
def show_report() -> None:
    st.code(corr.report_markdown(corr.load_corrections()), language="markdown", wrap_lines=True)


@dialog("Clear all triage notes", width="small")
def clear_notes() -> None:
    n = len(corr.load_corrections())
    ui.note(f"Deletes {plural(n, 'note')}. This cannot be undone.")
    if st.button(f"Delete {plural(n, 'note')}", key="clear_notes_confirm", type="primary"):
        corr.clear_corrections()
        close()
        st.rerun()
