"""The list of charges every page shows the same way, and the dialog its Fix opens."""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

import page_nav
import ui
from budget_model import explain as explain_budget_model
from viz import category_name, first_names, humanize_atom, money_cents, provenance_why, short_day
from views._widgets import open_fix

FIRST_ROWS, MORE_ROWS = 100, 300
_COLUMNS = {
    "date": ui.col("date", "Date", 78),
    "amount": ui.col("amount", "Amount", 78, "r", tip="A negative amount is money back."),
    "merchant": ui.col("merchant", "Merchant", None, min=150),
    "budget": ui.col("budget", "Budget", 118, tip="The budget line it counts under. Blank is not budget spending.\n\n"
                                                  + explain_budget_model().replace("`", "")),
    "category": ui.col("category", "Category", 118),
    "sub": ui.col("sub", "Subcategory", 132),
    "person": ui.col("person", "Person", 66),
    "account": ui.col("account", "Account", 134),
    "note": ui.col("note", "Note", 130),
    "text": ui.col("text", "Description", None, min=150),
    "why": ui.col("why", "Why", 190, tip="Who set the category: a rule, the local model, a review or you.\n"
                                         "Blank is the bank's own."),
    "code": ui.col("code", "Code", 230, tip="The bank's category code."),
    "sure": ui.col("sure", "Confidence", 100),
    "fix": ui.col("fix", "", 48, "r", kind="acts", sort=False),
}
DETAIL = ["why", "code", "sure"]
# What a column header sorts on.
SORTS_ON = {"date": "date_resolved", "amount": "abs_amount", "merchant": "merchant", "budget": "budget_cat",
            "category": "tier1", "sub": "tier2", "person": "person", "account": "account_name",
            "note": "budget_note", "text": "name", "code": "atom", "sure": "confidence"}


def _blank(value) -> str:
    return "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


def _why(row) -> str:
    return provenance_why(_blank(row.get("category_update_step")), _blank(row.get("category_update_reason")),
                          bool(row.get("review_pending")) and not pd.isna(row.get("review_pending")))


def cells(row: dict, newest: date, people: dict[str, str]) -> dict:
    budget, text = _blank(row.get("budget_cat")), _blank(row.get("name"))
    return {
        "date": ui.cell(short_day(row["date_resolved"], newest), s=row["date_resolved"]),
        "amount": ui.cell(money_cents(row["display_amount"]), bold=True, s=float(row["display_amount"])),
        "merchant": _blank(row.get("merchant")) or text,
        "budget": category_name(budget) if budget else "",
        "category": category_name(_blank(row.get("tier1"))), "sub": category_name(_blank(row.get("tier2"))),
        "person": people.get(_blank(row.get("person")), ""), "account": _blank(row.get("account_name")),
        "note": _blank(row.get("budget_note")), "text": ui.cell(text, tone="muted"),
        "why": _why(row), "code": humanize_atom(row.get("atom")).capitalize(), "sure": _blank(row.get("confidence")).lower(),
        "fix": [{"id": "fix", "v": "Fix"}],
    }


def charges(rows: pd.DataFrame, key: str, columns: list[str], *, newest: date, label: str = "Charges",
            order: tuple[str, bool] | None = None, check: bool = False, pick: bool = False, maxh: int | None = None,
            rh: int = 26, widths: dict[str, int] | None = None, scope: str = "transaction", empty: str = "No charges") -> dict | None:
    """The charges in ``rows``, newest first unless ``order`` (a column and whether it runs
    down) or a pressed header says otherwise. Fix opens here; anything else is returned."""
    order_key, limit_key = f"_{key}_order", f"_{key}_limit"

    def on_event(event: dict) -> None:
        if event["type"] == "sort":
            st.session_state[order_key] = (event["k"], event["down"])
        elif event["type"] == "more":
            shown, size = st.session_state.get(limit_key, (len(rows), FIRST_ROWS))
            st.session_state[limit_key] = (shown, size + MORE_ROWS)

    k, down = st.session_state.get(order_key) or order or ("date", True)
    size, limit = st.session_state.get(limit_key, (len(rows), FIRST_ROWS))
    if size != len(rows):
        limit = FIRST_ROWS
    ordered = rows.sort_values(SORTS_ON.get(k, "date_resolved"), ascending=not down, kind="stable") if len(rows) else rows
    people = first_names(st.session_state[page_nav.CUBE_KEY].distinct("person"))
    shown = [{"id": str(r["transaction_id"]), "name": _blank(r.get("merchant")), "c": cells(r, newest, people), "dim": bool(r.get("hidden"))}
             for r in ordered.head(limit).to_dict("records")]
    left = len(rows) - len(shown)
    columns_shown = [_COLUMNS[c] | {"w": (widths or {}).get(c, _COLUMNS[c]["w"])} for c in columns]
    event = ui.table(key, columns_shown, shown, label=label, check=check, pick=pick, rh=rh, maxh=maxh,
                     sort={"k": k, "down": down}, more=f"{left:,} more" if left else "", empty=empty, on_event=on_event)
    if event and event["type"] == "act":
        open_fix(event["id"], scope)
    return event


def order_of(key: str) -> tuple[str, bool] | None:
    return st.session_state.get(f"_{key}_order")


def forget_order(key: str) -> None:
    st.session_state.pop(f"_{key}_order", None)
