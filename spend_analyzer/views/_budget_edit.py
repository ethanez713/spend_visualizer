"""Budget edits from the UI: set a budget category, exclusion or note on the rows a view
shows, as intents in the shared log (see ``budget_edits``)."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import budget_edits
import manual_edits
import merchant_merge
from viz import md_text, plural
from views._widgets import all_raw_records, raw_record

KEEP_CATEGORY = "Keep the category (note only)"
EXCLUDE = "Not budget spending"
MAX_ROWS = 500


def bulk_panel(rows: pd.DataFrame, *, search: str, categories: list[str], key: str) -> None:
    """A panel under a transaction table that applies one budget edit to the rows shown,
    to every row of their merchant, or to every row whose description holds the search."""
    err = manual_edits.status()
    if err:
        st.caption(f"Budget edits unavailable: {err}")
        return
    with st.expander(f"Set the budget category for these {plural(len(rows), 'row')}"):
        choice = st.selectbox("Budget category", [KEEP_CATEGORY, *categories, EXCLUDE],
                              key=f"{key}_category")
        note = st.text_input("Note", key=f"{key}_note",
                             placeholder="Optional, e.g. the trip it belongs to")
        scopes = _scopes(rows, search)
        scope = st.radio("Apply to", list(scopes), format_func=scopes.get, key=f"{key}_scope")
        category = None if choice in (KEEP_CATEGORY, EXCLUDE) else choice
        changing = _rows_changing(rows, category, choice == EXCLUDE)
        st.caption(f"{changing} of the {len(rows)} rows shown would change budget category."
                   if choice != KEEP_CATEGORY else "Only the note is written.")
        if scope != "transaction":
            st.caption(f"This rule covers {plural(_covered(rows, scope, search), 'transaction')} in the "
                       "archive, whatever the filters show, and every future one.")
        if st.button("Apply", key=f"{key}_apply", type="primary"):
            _apply(rows, scope, category=category, exclude=choice == EXCLUDE, note=note,
                   phrase=search)


def _scopes(rows: pd.DataFrame, search: str) -> dict[str, str]:
    scopes = {"transaction": f"just these {plural(len(rows), 'row')}"}
    merchants = rows["merchant"].dropna().unique()
    if len(merchants) == 1 and _names_a_merchant(rows.iloc[0]["transaction_id"]):
        scopes["merchant"] = f"every transaction from “{md_text(merchants[0])}”, including future ones"
    if len(manual_edits.normalize_phrase(search)) >= 4:
        scopes["description"] = f"every transaction whose description contains “{md_text(search)}”"
    return scopes


def _names_a_merchant(transaction_id: str) -> bool:
    """Plaid names no merchant on some rows (the table then shows the description), and
    nothing but a description phrase can generalize those."""
    record = raw_record(transaction_id) or {}
    return bool(record.get("merchant_entity_id") or record.get("merchant_name"))


def _rows_changing(rows: pd.DataFrame, category: str | None, exclude: bool) -> int:
    current = rows["budget_cat"]
    if exclude:
        return int(current.notna().sum())
    return int((current != category).sum()) if category else 0


def _apply(rows: pd.DataFrame, scope: str, *, category, exclude: bool, note: str,
           phrase: str) -> None:
    try:
        if scope == "transaction":
            if len(rows) > MAX_ROWS:
                st.error(f"That is {len(rows)} rows; narrow the filters to {MAX_ROWS} or fewer, "
                         "or apply to a merchant or a description phrase instead.")
                return
            records = [r for r in map(raw_record, rows["transaction_id"]) if r is not None]
            edits = [budget_edits.build_edit(r, scope=scope, category=category, exclude=exclude,
                                             note=note) for r in records]
        else:
            edits = [budget_edits.build_edit(r, scope=scope, category=category, exclude=exclude,
                                             note=note, phrase=phrase)
                     for r in _rule_sources(rows, scope, phrase)]
        written = budget_edits.append_edits(edits)
    except (ValueError, OSError) as e:
        st.error(f"Could not save the budget edit: {e}")
        return
    st.toast(f"Saved {written} budget edit{'s' if written != 1 else ''}. Revoke from Overrides.")
    st.rerun()


def _rule_sources(rows: pd.DataFrame, scope: str, phrase: str) -> list[dict]:
    """The raw records to write the rule from: for a phrase, one the phrase occurs in (the
    transformer refuses a phrase its source row does not contain); for a merchant, one for
    each merchant merged into it."""
    for tid in rows["transaction_id"]:
        record = raw_record(tid)
        if record and scope == "merchant":
            return merchant_merge.representatives(record, all_raw_records())
        if record and manual_edits.description_matches([record], phrase):
            return [record]
    raise ValueError("no row shown can be used to write that rule")


def _covered(rows: pd.DataFrame, scope: str, phrase: str) -> int:
    try:
        rules = [budget_edits.build_edit(r, scope=scope, note="preview", phrase=phrase)
                 for r in _rule_sources(rows, scope, phrase)]
    except ValueError:
        return 0
    return len(manual_edits.covered_records(rules, all_raw_records()))
