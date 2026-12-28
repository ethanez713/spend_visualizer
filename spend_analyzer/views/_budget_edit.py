"""Budget edits from the UI: set a budget line, exclusion or note on the rows a view
shows, as intents in the shared log (see ``budget_edits``)."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import budget_edits
import manual_edits
import merchant_merge
import page_nav
import settings
import ui
from budget_table import known_categories
from config_io import load_budget
from ui.dialogs import dialog
from viz import md_text, plural
from views._widgets import all_raw_records, raw_record, save_and_rerun

KEEP_CATEGORY = "Keep the line, only write the note"
EXCLUDE = "Not budget spending"
MAX_ROWS = 500


@dialog("Set budget line")
def open_bulk(transaction_ids: list[str], search: str) -> None:
    df = st.session_state[page_nav.CUBE_KEY].df
    budget_form(df[df["transaction_id"].astype(str).isin(transaction_ids)], search=search, key="txn_budget")


def _choices() -> list[str]:
    present = st.session_state[page_nav.CUBE_KEY].df["budget_cat"].dropna().unique()
    return known_categories(settings.apply_to(load_budget()), present)


def budget_form(rows: pd.DataFrame, *, search: str, key: str) -> None:
    """One budget edit for the rows given, for every row of their merchant, or for every row
    whose description holds the search."""
    err = manual_edits.status()
    if err:
        ui.note(f"The budget line cannot be changed: {err}", "bad")
        return
    choice = st.selectbox("Budget line", [KEEP_CATEGORY, *_choices(), EXCLUDE], key=f"{key}_category")
    note = st.text_input("Note", key=f"{key}_note", placeholder="For example the trip it belongs to")
    scopes = _scopes(rows, search)
    scope = st.radio("Apply to", list(scopes), format_func=scopes.get, key=f"{key}_scope")
    category = None if choice in (KEEP_CATEGORY, EXCLUDE) else choice
    changing = _rows_changing(rows, category, choice == EXCLUDE)
    covers = "" if scope == "transaction" else f". The rule covers {plural(_covered(rows, scope, search), 'charge')} in the archive and future ones"
    ui.note(("Only the note is written" if choice == KEEP_CATEGORY else f"{changing:,} of {len(rows):,} would change budget line") + covers)
    if st.button("Save", key=f"{key}_apply", type="primary"):
        _apply(rows, scope, category=category, exclude=choice == EXCLUDE, note=note, phrase=search)


def _scopes(rows: pd.DataFrame, search: str) -> dict[str, str]:
    scopes = {"transaction": "This charge" if len(rows) == 1 else f"These {len(rows):,} charges"}
    merchants = rows["merchant"].dropna().unique()
    if len(merchants) == 1 and _names_a_merchant(rows.iloc[0]["transaction_id"]):
        scopes["merchant"] = f"Every charge from {md_text(merchants[0])}, past and future"
    if len(manual_edits.normalize_phrase(search)) >= 4:
        scopes["description"] = f"Every charge whose description contains {md_text(search)}"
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
                st.error(f"{len(rows):,} charges is more than the {MAX_ROWS} one edit can hold. "
                         "Narrow the list, or apply it to a merchant or a phrase.")
                return
            records = [r for r in map(raw_record, rows["transaction_id"]) if r is not None]
            edits = [budget_edits.build_edit(r, scope=scope, category=category, exclude=exclude,
                                             note=note) for r in records]
        else:
            edits = [budget_edits.build_edit(r, scope=scope, category=category, exclude=exclude,
                                             note=note, phrase=phrase)
                     for r in _rule_sources(rows, scope, phrase)]
    except (ValueError, OSError) as e:
        st.error(md_text(f"Could not save: {e}"))
        return
    save_and_rerun(lambda: budget_edits.append_edits(edits),
                   f"Saved {plural(len(edits), 'budget edit')}. Revoke on Overrides.")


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
