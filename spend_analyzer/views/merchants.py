"""Merchants: what each one costs, the charges behind it, and which ones repeat."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

import manual_edits
import merchant_merge
import page_nav
import recurring
import state
import ui
from cube import Cube, GroupingSpec
from periods import add_months
from ui.bar import Bar
from ui.dialogs import dialog
from viz import md_text, blank_if_missing, category_name, num, plural, short_day, usd
from views._charges import charges
from views._widgets import open_fix, save_and_rerun

RECURRING_MONTHS = 12
SOON_DAYS = 30


def render(cube: Cube, bar: Bar) -> None:
    bar.period()
    bar.person()
    bar.facets()
    text = bar.find("merchant_search")
    bar.gap()
    duplicates = _possible_duplicates(cube) if manual_edits.status() is None else []
    if duplicates and bar.box.button(f"Possible duplicates {len(duplicates)}", key="open_duplicates"):
        open_duplicates()
    spec = bar.spec()
    rows = cube.filtered(GroupingSpec(filters={**spec.filters, "flow": "spend"}, date_from=spec.date_from,
                                      date_to=spec.date_to, include_hidden=True))
    with st.container(key="content"):
        if rows.empty:
            ui.attention("No merchants", "Nothing matches these filters.")
        else:
            _page(rows, text, bar)
        # Cadence and the next charge are read from the latest year whatever the period: one
        # that ends earlier would call every subscription overdue.
        _repeating(cube.filtered(GroupingSpec(filters={**spec.filters, "flow": "spend"}, include_hidden=True,
                                              date_from=str(add_months(bar.archive_end, -RECURRING_MONTHS)))), bar.archive_end)


def _merchant_table(rows: pd.DataFrame) -> pd.DataFrame:
    out = rows.groupby("merchant_id").agg(
        name=("merchant", "first"), logo=("logo_url", "first"), category=("tier1", "first"), total=("spend", "sum"),
        refunds=("refund", "sum"), rows=("refund", "size"), first=("date_resolved", "min"), last=("date_resolved", "max")).reset_index()
    out["visits"] = (out["rows"] - out["refunds"]).astype(int)
    out["avg"] = out["total"] / out["visits"].where(out["visits"] > 0)
    return out.sort_values("total", ascending=False).reset_index(drop=True)


def _page(rows: pd.DataFrame, text: str, bar: Bar) -> None:
    everyone = _merchant_table(rows)
    # One whose refunds cancel its charges costs nothing, but Find still reaches it.
    listed = everyone[everyone["total"] > 0]
    for term in text.lower().split():
        listed = (everyone if term == text.lower().split()[0] else listed)
        listed = listed[listed["name"].str.lower().str.contains(term, regex=False)]
    listed = listed.reset_index(drop=True)
    shown = st.session_state.get(page_nav.MERCHANT_KEY)
    if text and len(listed) and shown not in set(listed["name"]):
        shown = listed["name"].iloc[0]
    if shown is None and len(listed):
        shown = listed["name"].iloc[0]
    left, right = st.columns([612, 608])
    with left:
        _list(listed, everyone, shown, bar.archive_end)
    with right:
        match = rows[rows["merchant"] == shown]
        if len(match):
            _detail(rows, match, str(shown), bar.archive_end)
        else:
            with ui.panel("merchant", str(shown or "Merchant"), stretch=True):
                ui.note(f"No spending at {shown} in this period." if shown else "No merchant matches.")


def _list(listed: pd.DataFrame, everyone: pd.DataFrame, shown, newest: date) -> None:
    logos = bool(st.session_state.get("merchant_logos"))

    def pick(event: dict) -> None:
        if event["type"] == "pick":
            st.session_state[page_nav.MERCHANT_KEY] = names[event["id"]]

    names = dict(zip(listed["merchant_id"].astype(str), listed["name"]))
    picked = next((i for i, name in names.items() if name == shown), None)
    columns = [ui.col("name", "Merchant", None, min=150, stick=True), ui.col("category", "Category", 104), ui.col("total", "Total", 64, "r"), ui.col("visits", "Visits", 52, "r"),
               ui.col("avg", "Avg", 56, "r"), ui.col("first", "First", 66, "r"), ui.col("last", "Last", 66, "r")]
    if logos:
        columns.insert(0, ui.col("logo", "", 36, kind="img", sort=False))
    with ui.panel("merchants", "Merchants", f"{len(listed):,} of {len(everyone):,}", stretch=True) as panel:
        panel.tools.toggle("Logos", key="merchant_logos", persist_state="session",
                           help="Your browser loads them from Plaid's servers, which then see which merchants are on screen.")
        ui.table("merchant_pick", columns, [{
            "id": str(r["merchant_id"]), "name": r["name"], "dim": state.is_hidden("merchant_id", r["merchant_id"]), "c": {
                "logo": {"v": blank_if_missing(r["logo"])} if logos else None, "name": ui.cell(r["name"], tip="Left out of the totals" if state.is_hidden("merchant_id", r["merchant_id"]) else ""),
                "category": ui.cell(category_name(r["category"]), tone="muted"),
                "total": ui.cell(num(r["total"]), bold=True, s=float(r["total"])), "visits": f"{r['visits']:,}", "avg": ui.cell(num(r["avg"]), s=float(r["avg"]) if r["avg"] == r["avg"] else 0),
                "first": ui.cell(short_day(r["first"], newest), s=r["first"]), "last": ui.cell(short_day(r["last"], newest), s=r["last"])}}
            for r in listed.to_dict("records")], pick=True, picked=picked, label="Merchants", rh=30, maxh=420, empty="No merchant matches", on_event=pick)


def _detail(rows: pd.DataFrame, sub: pd.DataFrame, name: str, newest: date) -> None:
    mid = sub["merchant_id"].iloc[0]
    # Every month of the period, so a gap reads as a month without a visit.
    months = pd.period_range(rows["month"].min(), rows["month"].max(), freq="M").strftime("%Y-%m")
    monthly = sub.groupby("month")["spend"].sum().reindex(months, fill_value=0.0)
    visits, total = int((~sub["refund"]).sum()), float(sub["spend"].sum())
    hidden = state.is_hidden("merchant_id", mid)
    with ui.panel("merchant", name, f"{usd(total)}, {plural(visits, 'visit')}" + (f", {usd(total / visits)} average" if visits else ""), stretch=True) as panel:
        if panel.tools.button("Show in totals" if hidden else "Hide", key=f"hide_merch_{mid}", help=None if hidden else "Leaves it out of every total"):
            state.toggle_hidden("merchant_id", mid, name)
            st.rerun()
        if manual_edits.status() is None and panel.tools.button("Merge", key="open_merge"):
            open_merge(mid, name)
        if panel.tools.button("Fix", key="fix_merchant"):
            open_fix(str(sub.sort_values("date_resolved")["transaction_id"].iloc[-1]), "merchant")
        with st.container(key="pad_merchant"):
            dates = [date.fromisoformat(f"{m}-01") for m in months]
            ui.chart("merchant_months", "bars", height=108, label=f"Spending at {name} by month",
                     cats=[f"{d:%b}" for d in dates], full=[f"{d:%B %Y}" for d in dates], values=[round(float(v), 2) for v in monthly])
        columns = ["date", "amount", "budget", "category", "person", "account", "fix"]
        charges(sub, "merchant_charges", columns, newest=newest, label=f"Charges at {name}", maxh=292, rh=29, widths={"date": 66, "budget": 106, "category": 106, "person": 58})


@dialog("Merge merchants")
def open_merge(merchant_id: str, name: str) -> None:
    merchants = merchant_merge.merchants(st.session_state[page_nav.CUBE_KEY].df)
    others = merchants[merchants["merchant_id"] != merchant_id].sort_values("name")
    names = dict(zip(others["merchant_id"], others["name"]))
    ui.note("Groups two names of one merchant everywhere. The one with more charges keeps its name. Categories stay as they are.")
    other = st.selectbox(f"Same as {md_text(name)}", list(names), format_func=names.get, index=None,
                         key=f"mm_pick_{merchant_id}", placeholder=f"Find among {len(names):,} merchants")
    if st.button("Merge", key=f"mm_manual_{merchant_id}", type="primary", disabled=other is None):
        pair = merchants[merchants["merchant_id"].isin([merchant_id, other])].to_dict("records")
        if len(pair) < 2:
            st.error("One of the two has no spending to merge.")
            return
        kept, absorbed = merchant_merge.kept_first(*pair)
        _merge(absorbed["merchant_id"], kept)


def _merge(absorbed_id: str, kept: dict) -> None:
    def show_kept() -> None:
        st.session_state[page_nav.MERCHANT_KEY] = kept["name"]

    save_and_rerun(lambda: manual_edits.merge_merchants(absorbed_id, kept["merchant_id"], kept["name"]),
                   f"Merged into {kept['name']}. Revoke it on Overrides.", after=show_kept)


def _possible_duplicates(cube: Cube) -> list[dict]:
    held = st.session_state.get("_duplicates")
    if held is None or held[0] is not cube:
        decided = merchant_merge.rejected_pairs(merchant_merge.load_entries())
        held = st.session_state["_duplicates"] = (cube, merchant_merge.candidates(cube.df, decided))
    return held[1]


@dialog("Possible duplicates")
def open_duplicates() -> None:
    pairs = _possible_duplicates(st.session_state[page_nav.CUBE_KEY])
    ui.note("Names that look like one merchant, over all your history. A merge groups them everywhere; categories stay as they are.")
    by_id = {f"{p['absorbed']['merchant_id']}_{p['kept']['merchant_id']}": p for p in pairs}

    def seen(m: dict) -> str:
        return f"{plural(m['visits'], 'visit')}, {usd(m['total'])}"

    event = ui.table("duplicates", [ui.col("a", "Name", None, min=120), ui.col("b", "Looks like", None, min=120), ui.col("category", "Category", 110), ui.col("x", "", 176, "r", kind="acts", sort=False)],
                     [{"id": i, "name": f"{p['absorbed']['name']} and {p['kept']['name']}", "c": {
                         "a": ui.cell(p["absorbed"]["name"], tip=seen(p["absorbed"])), "b": ui.cell(p["kept"]["name"], tip=seen(p["kept"])), "category": category_name(p["kept"]["category"]),
                         "x": [{"id": "merge", "v": "Merge", "tip": f"Keeps the name {p['kept']['name']}"}, {"id": "distinct", "v": "Not the same"}]}} for i, p in by_id.items()],
                     label="Possible duplicates", rh=36, maxh=420, empty="None left")
    if event and event["type"] == "act":
        pair = by_id[event["id"]]
        if event["act"] == "merge":
            _merge(pair["absorbed"]["merchant_id"], pair["kept"])
        else:
            save_and_rerun(lambda: manual_edits.mark_merchants_distinct(pair["absorbed"]["merchant_id"], pair["kept"]["merchant_id"]),
                           "Kept apart. Revoke it on Overrides.")


def _repeating(rows: pd.DataFrame, anchor: date) -> None:
    sched = recurring.schedule(rows[(rows["recurrence"] == "recurring") & ~rows["hidden"]], anchor)
    soon = (anchor + timedelta(days=SOON_DAYS)).isoformat()
    due = sched[sched["Next expected"].notna() & ~sched["Overdue"] & (sched["Next expected"].fillna("") <= soon)]
    overdue = int(sched["Overdue"].sum())
    note = (f"{usd(sched['Monthly'].sum())} a month, {usd(due['Typical charge'].sum())} in the next {SOON_DAYS} days, {overdue} of {len(sched)} overdue"
            if len(sched) else "")

    def pick(event: dict) -> None:
        if event["type"] == "pick":
            st.session_state[page_nav.MERCHANT_KEY] = names[event["id"]]

    names = dict(zip(sched["merchant_id"].astype(str), sched["Merchant"]))
    with ui.panel("repeating", f"Repeating, from the last {RECURRING_MONTHS} months", note):
        ui.table("recurring_pick", [ui.col("name", "Merchant", None, min=160, stick=True), ui.col("category", "Category", 124), ui.col("every", "Every", 118), ui.col("amount", "Amount", 80),
                                    ui.col("typical", "Typical", 84, "r"), ui.col("month", "A month", 84, "r"), ui.col("count", "Charges", 74, "r"), ui.col("last", "Last", 90, "r"),
                                    ui.col("next", "Next", 150, "r", tip="A date gone by without a charge often means it was cancelled.")],
                 [{"id": str(r["merchant_id"]), "name": r["Merchant"], "c": {
                     "name": ui.cell(r["Merchant"], go=True), "category": category_name(r["Category"]), "every": r["Cadence"].removeprefix("every "), "amount": r["Amount"],
                     "typical": ui.cell(num(r["Typical charge"]), s=float(r["Typical charge"])), "month": ui.cell(num(r["Monthly"]), bold=True, s=float(r["Monthly"])),
                     "count": f"{r['Charges']:,}", "last": ui.cell(short_day(r["Last"], anchor), s=r["Last"]),
                     "next": ui.cell(short_day(r["Next expected"], anchor) + (", overdue" if r["Overdue"] else ""), tone="bad" if r["Overdue"] else "", s=r["Next expected"] or "")}}
                  for r in sched.to_dict("records")], pick=True, label="Repeating charges", on_event=pick, empty="No charge repeats under these filters")
