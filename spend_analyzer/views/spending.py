"""Spending: where the money went by month, and the charges behind any part of it.

``ROOT_KEY`` is the single focus: a table row, a chart part or a breadcrumb sets it, and it
narrows the list of charges. The list's own filters (find, category, least amount, what is
still undecided) stack on the focus and leave the table and the chart whole. Other pages
open this one on a row's focus, filter or period (see ``page_nav``).
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any

import pandas as pd
import streamlit as st

import page_nav
import state
import theme
import ui
from config_io import Budget
from cube import CATEGORY_LEVELS, Cube, GroupingSpec
from periods import add_months, averaging_months, covered_from, month_end, month_span, previous_period
from ui.bar import Bar, span
from viz import category_name, humanize_atom, md_text, net_amount, num, pct, plural, sanitize_for_csv, signed, usd
from views._budget_edit import open_bulk
from views._charges import DETAIL, charges, order_of
from views._widgets import open_triage

GROUPS = {"tier1": "Category", "tier2": "Subcategory", "merchant": "Merchant", "person": "Person",
          "account_name": "Account", "channel": "Channel", "tier0": "Necessity", "atom": "Code"}
SHOWN_AS = ["Table", "Treemap", "Wheel"]
ROOT_KEY = "wheel_root"
PERIOD_KEY = "_spend_period"
BUDGET_KEY = "_spend_budget"
LEVEL_KEY = "_spend_level_value"
CELL_KEY = "_spend_cell"
GRID_KEY = "spend_grid"
LIST_KEY = "spend_list"
_SORTS = {"Newest": ("date", True), "Oldest": ("date", False), "Largest": ("amount", True), "Smallest": ("amount", False)}
_EXPORT_COLS = ["date_resolved", "name", "merchant", "budget_cat", "tier1", "tier2", "atom", "flow",
                "display_amount", "person", "account_name", "budget_note"]
# Past this many months the grid's columns are years.
MAX_MONTH_COLUMNS = 24
CHART_LEVELS = 3
# Spending with no budget line, as another page names it.
NO_LINE = "Not in the budget"


def search(rows: pd.DataFrame, text: str) -> pd.DataFrame:
    """Rows whose description or merchant contains every whitespace-separated term."""
    hay = (rows["name"].fillna("") + " " + rows["merchant"].fillna("")).str.lower()
    mask = pd.Series(True, index=rows.index)
    for term in text.lower().split():
        mask &= hay.str.contains(term, regex=False)
    return rows[mask]


def unclassified_transfers(rows: pd.DataFrame) -> pd.DataFrame:
    """Transfers the budget ignores and nobody has decided about yet: a Venmo paid back,
    a group booking split, money moved between accounts."""
    return rows[(rows["flow"] == "excluded") & rows["atom"].str.startswith("TRANSFER_")
                & (rows["budget_edit_id"] == "")]


def _disp(col: str, v) -> str:
    if col == "atom":
        return humanize_atom(v).capitalize()
    return category_name(v) if col in ("tier1", "tier2") else str(v)


def _apply_pending_nav() -> None:
    nav = st.session_state.pop(page_nav.NAV_KEY, None)
    if not nav:
        return
    st.session_state[ROOT_KEY] = nav["focus"]
    st.session_state["txn_search"] = nav["filters"].get("search", "")
    st.session_state["txn_cats"] = []
    st.session_state["txn_min"] = 0.0
    st.session_state[CELL_KEY] = None
    st.session_state[BUDGET_KEY] = nav["filters"].get("budget_cat")
    st.session_state[LEVEL_KEY] = nav["filters"].get("level")
    st.session_state[PERIOD_KEY] = nav["period"]


def render(cube: Cube, bar: Bar, budget: Budget) -> None:
    _apply_pending_nav()
    bar.period()
    bar.person()
    flow = bar.flow()
    bar.facets()
    text = bar.find("txn_search")
    least = _least_amount(bar)
    _sort_control(bar)
    spec = bar.spec()
    period = st.session_state.get(PERIOD_KEY)
    if period:
        # A period opened from another page narrows this page only.
        spec = replace(spec, date_from=period[0], date_to=period[1])
    measure = "income" if flow == "income" else "spend"
    with st.container(key="content"):
        _figures(cube, spec, measure, bar.earliest)
        _breakdown(cube, spec, measure, bar)
        _charges_panel(cube, bar, spec, text, least)


def _least_amount(bar: Bar) -> float:
    held = float(st.session_state.get("txn_min") or 0)
    with bar.drop("min", "Min", f"${held:,.0f}"):
        return st.number_input("Least amount", min_value=0.0, value=0.0, step=50.0, key="txn_min", persist_state="session")


def _sort_control(bar: Bar) -> None:
    """The list's header sorts too, so the control shows whichever was used last."""
    now = order_of(LIST_KEY) or _SORTS["Newest"]
    name = next((n for n, order in _SORTS.items() if order == now), None)
    names = [n for n in _SORTS]

    def choose() -> None:
        st.session_state[f"_{LIST_KEY}_order"] = _SORTS[st.session_state["txn_sort"]]
        bar.close("sort")

    st.session_state["txn_sort"] = name
    with bar.drop("sort", "Sort", name or "By column"):
        st.radio("Sort", names, key="txn_sort", on_change=choose)


# -- figures ----------------------------------------------------------------
def _figures(cube: Cube, spec: GroupingSpec, measure: str, earliest: date) -> None:
    months = _averaging_months(cube, spec, measure)
    whole = cube.rollup(GroupingSpec(group_by=["month"], filters=spec.filters, date_from=spec.date_from, date_to=spec.date_to,
                                     measures=[measure], order_by=None))
    monthly = whole.set_index("month")[measure].reindex(months, fill_value=0.0) if len(whole) else pd.Series(dtype=float)
    by = cube.filtered(replace(spec, filters={**spec.filters, "flow": measure}))
    total = float(by[measure].sum())
    before = _before(cube, spec, earliest)
    was = cube.total(before)[measure] if before else None
    year = float(monthly.mean()) * 12 if len(monthly) else 0.0
    items = [
        ui.figure("Total" if measure == "spend" else "Income", usd(total), plural(len(by), "charge" if measure == "spend" else "deposit")),
        ui.figure("Before", usd(was), f"{signed(total - was, '$')} since", tip="The same length of time just before this period.") if was is not None else None,
        ui.figure("A year at this rate", usd(year), f"from {plural(len(months), 'month')}", tip="The whole months in the period, averaged, times 12."),
    ]
    if measure == "spend":
        tier1 = by.groupby("tier1")["spend"].sum()
        mortgage, home = float(tier1.get("Mortgage", 0)), float(tier1.get("House", 0))
        need = by.groupby("tier0")["spend"].sum()
        items += [ui.figure("Less mortgage", usd(total - mortgage)), ui.figure("Less mortgage and home", usd(total - mortgage - home))]
        items += [ui.figure(name, usd(need.get(name, 0)), pct(need.get(name, 0) / total * 100) if total else "") for name in ("Necessary", "Discretionary")]
    ui.figures("spend_figures", items)


def _before(cube: Cube, spec: GroupingSpec, earliest: date) -> GroupingSpec | None:
    """The period just before this one; None when the archive does not cover it."""
    first, last = (date.fromisoformat(d) for d in spec.bounds())
    prev_from, prev_to = previous_period(first, last)
    return replace(spec, date_from=str(prev_from), date_to=str(prev_to)) if covered_from(prev_from, earliest) else None


def _averaging_months(cube: Cube, spec: GroupingSpec, measure: str = "spend") -> list[str]:
    present = cube.rollup(GroupingSpec(group_by=["month"], filters=spec.filters, date_from=spec.date_from,
                                       date_to=spec.date_to, measures=[measure], order_by=None, include_hidden=True))
    return averaging_months(*spec.bounds(), present["month"].tolist())


# -- the table and the charts -------------------------------------------------
def _breakdown(cube: Cube, spec: GroupingSpec, measure: str, bar: Bar) -> None:
    column = st.session_state.get("spend_level") or "tier1"
    shown_as = st.session_state.get("spend_as") or "Table"
    pivot = _pivot(cube, spec, column, measure)
    years = len(pivot.columns) > MAX_MONTH_COLUMNS
    title = f"{GROUPS[column]} by {'year' if years else 'month'}" if shown_as == "Table" else "Where it went"
    with ui.panel("breakdown", title) as panel:
        if shown_as == "Table":
            panel.tools.segmented_control("Group by", list(GROUPS), format_func=GROUPS.get, default="tier1", required=True,
                                          key="spend_level", label_visibility="collapsed", persist_state="session")
        panel.tools.segmented_control("Show as", SHOWN_AS, default="Table", required=True, key="spend_as",
                                      label_visibility="collapsed", persist_state="session")
        if shown_as == "Table":
            _grid(cube, spec, column, measure, pivot, years, bar, panel)
        else:
            _hierarchy(cube, spec, shown_as)


def _pivot(cube: Cube, spec: GroupingSpec, column: str, measure: str) -> pd.DataFrame:
    """Value by month, hidden values included; every month of the period has a column."""
    long = _by_value(cube, spec, column, measure, "month")
    if long.empty:
        return pd.DataFrame()
    wide = long.pivot_table(index=column, columns="month", values=measure, aggfunc="sum").fillna(0.0)
    first, last = wide.columns.min(), wide.columns.max()
    months, at = [], date.fromisoformat(f"{first}-01")
    while f"{at:%Y-%m}" <= last:
        months.append(f"{at:%Y-%m}")
        at = add_months(at, 1)
    wide = wide.reindex(columns=months, fill_value=0.0)
    return wide[(wide.abs() > .004).any(axis=1)]


def _by_value(cube: Cube, spec: GroupingSpec, column: str, measure: str, *also: str) -> pd.DataFrame:
    """One measure by value. A row left out of the totals for another reason, such as its
    shop being hidden, is left out of its value too, so the values add up to the total; a
    value that is itself hidden still shows what it holds."""
    asked = GroupingSpec(group_by=[column, *also], filters=spec.filters, date_from=spec.date_from, date_to=spec.date_to,
                         measures=[measure], order_by=None)
    whole = cube.rollup(replace(asked, include_hidden=True))
    hidden = whole[column].map(lambda v: state.is_hidden(column, v)).astype(bool)
    return pd.concat([cube.rollup(asked), whole[hidden]], ignore_index=True)


def _grid(cube, spec, column, measure, pivot, years, bar, panel) -> None:
    if pivot.empty:
        ui.note("Nothing matches these filters.")
        return
    counts = _by_value(cube, replace(spec, filters={**spec.filters, "flow": measure}), column, "count").set_index(column)["count"]
    months = _averaging_months(cube, spec, measure)
    before = _before(cube, spec, bar.earliest)
    was = None if before is None else _by_value(cube, before, column, measure).set_index(column)[measure]
    parts = pivot.T.groupby(lambda m: m[:4]).sum().T if years else pivot
    totals = pivot.sum(axis=1).sort_values(ascending=False)
    hidden = {v for v in pivot.index if state.is_hidden(column, v)}
    seen = [v for v in totals.index if v not in hidden]
    whole = float(totals[seen].sum())
    average, last3 = pivot.reindex(columns=months, fill_value=0.0).mean(axis=1), pivot.reindex(columns=months[-3:], fill_value=0.0).mean(axis=1)
    top_share = max([float(totals[v]) / whole for v in seen] or [0]) if whole > 0 else 0

    def cells(value) -> dict:
        total = value is None
        pick = (lambda s: float(s.reindex(seen).sum())) if total else (lambda s: float(s.get(value, 0.0)))
        out: dict[str, Any] = {"name": ui.cell("Total" if total else _disp(column, value), go=not total)}
        row = parts.loc[seen].sum() if total else parts.loc[value]
        low, high = max(0.0, float(row.min())), float(row.max())
        for part in parts.columns:
            v = float(row[part])
            heat = 0 if total or v <= 0 or value in hidden else 1.0 if high - low < .005 else (v - low) / (high - low)
            out[part] = ui.cell(num(v) if abs(v) >= .005 else "–", s=v, h=round(heat, 2), act=abs(v) >= .005 and not total,
                                tone="muted" if abs(v) < .005 else "")
        out["total"] = ui.cell(num(pick(totals)), bold=True, s=pick(totals))
        out["avg"], out["last3"] = (ui.cell(num(pick(s)), tone="" if total else "muted", s=pick(s)) for s in (average, last3))
        if was is not None:
            change = pick(totals) - pick(was)
            out["change"] = ui.cell(signed(change), s=change, tone="muted" if abs(change) < .5 else "bad" if (change > 0) == (measure == "spend") else "good")
        out["count"] = ui.cell(f"{int(pick(counts)):,}", tone="" if total else "muted", s=pick(counts))
        if not total and value not in hidden and whole > 0:
            share = float(totals[value]) / whole
            out["share"] = {"p": round(share / top_share, 4) if top_share else 0, "v": pct(share * 100), "s": share}
        elif value in hidden:
            out["share"] = ui.cell("hidden", tone="muted", s=-1)
        return out

    head = [ui.col("name", GROUPS[column], None, min=170 if column in ("merchant", "atom", "tier2") else 126, stick=True)]
    head += [ui.col(p, p if years else _month_head(p, spec), 60, "r") for p in parts.columns]
    head[-1]["w"] = 66
    head.append(ui.col("total", "Total", 66, "r"))
    if len(months) > 1:
        head.append(ui.col("avg", "Avg / mo", 66, "r", tip=f"Whole months only: {month_span(months)}"))
    if len(months) > 3:
        head.append(ui.col("last3", "Last 3", 56, "r", tip=f"A month, on average: {month_span(months[-3:])}"))
    if was is not None:
        head.append(ui.col("change", "Change", 62, "r", tip="Against the same length of time just before."))
    head += [ui.col("count", "Count", 50, "r"), ui.col("share", "Share", 124, kind="share")]

    ids = {str(v): v for v in totals.index}
    focus = _focused_value(column)

    def on_event(event: dict) -> None:
        if event["type"] == "pick":
            _focus(cube, spec, measure, column, ids[event["id"]])
        elif event["type"] == "cell":
            _focus(cube, spec, measure, column, ids[event["id"]], keep=True)
            st.session_state[CELL_KEY] = _cell_period(event["col"], spec, bar)

    rows = [{"id": str(v), "name": _disp(column, v), "c": cells(v), "dim": v in hidden} for v in totals.index]
    picked = [ids[i] for i in ui.checked(f"{GRID_KEY}_{column}", rows)]
    if picked:
        _ticked_actions(cube, spec, measure, column, picked, panel)
    ui.table(f"{GRID_KEY}_{column}", head, rows, total=cells(None), label=f"Spending by {GROUPS[column].lower()} and month", pick=True, check=True,
             picked=None if focus is None else str(focus), rh=29, maxh=560, on_event=on_event)
    if hidden:
        ui.note(f"Hidden, left out of the totals: {', '.join(sorted(_disp(column, v) for v in hidden))}")


def _month_head(month: str, spec: GroupingSpec) -> str:
    first = date.fromisoformat(f"{month}-01")
    start, end = (date.fromisoformat(d) for d in spec.bounds())
    if month == f"{end:%Y-%m}" and end < month_end(first):
        return f"{first:%b} 1–{end.day}"
    if month == f"{start:%Y-%m}" and start > first:
        return f"{first:%b} {start.day}–"
    return f"{first:%b}" if first.month != 1 or start.year == end.year else f"{first:%b %y}"


def _cell_period(part: str, spec: GroupingSpec, bar: Bar) -> tuple[str, str, str]:
    first = date.fromisoformat(f"{part}-01" if len(part) == 7 else f"{part}-01-01")
    last = month_end(first) if len(part) == 7 else date(first.year, 12, 31)
    start, end = max(str(first), spec.bounds()[0]), min(str(last), spec.bounds()[1])
    return start, end, span(date.fromisoformat(start), date.fromisoformat(end), bar.archive_end)


def _focused_value(column: str):
    """The table row the focus stands for, or None."""
    level, root = st.session_state.get(LEVEL_KEY), st.session_state.get(ROOT_KEY) or []
    if level:
        return level[1] if level[0] == column else None
    if column in CATEGORY_LEVELS and len(root) == CATEGORY_LEVELS.index(column) + 1:
        return root[-1]
    return None


def _focus(cube, spec, measure, column, value, *, keep: bool = False) -> None:
    """Narrow the list to a row; picking the row again lets go of it."""
    again = _focused_value(column) == value
    st.session_state[CELL_KEY] = None
    if again and not keep:
        st.session_state[ROOT_KEY], st.session_state[LEVEL_KEY] = [], None
        return
    path = _path_to(cube, spec, measure, column, value) if column in CATEGORY_LEVELS else None
    # A value filed under more than one parent has no single place in the hierarchy.
    st.session_state[ROOT_KEY], st.session_state[LEVEL_KEY] = (path, None) if path else ([], (column, value))


def _path_to(cube, spec, measure, column, value) -> list | None:
    """The hierarchy path down to one table row, or None when the value sits under more
    than one parent (a merchant filed under two categories) and no single node holds it."""
    rows = cube.filtered(replace(spec, filters={**spec.filters, "flow": measure, column: value}, include_hidden=True))
    paths = rows[CATEGORY_LEVELS[:CATEGORY_LEVELS.index(column) + 1]].drop_duplicates()
    return paths.iloc[0].tolist() if len(paths) == 1 else None


def _ticked_actions(cube, spec, measure, column, picked: list, panel) -> None:
    all_hidden = all(state.is_hidden(column, v) for v in picked)
    names = [_disp(column, v) for v in picked]
    with st.container(key="pad_spend_ticked", horizontal=True, vertical_alignment="center", gap="small"):
        ui.note(f"{len(picked)} ticked")
        if st.button("Show in totals" if all_hidden else "Leave out of totals", key=f"hidebtn_{column}"):
            for value, name in zip(picked, names):
                state.unhide(column, value) if all_hidden else state.hide(column, value, name)
            ui.set_checked(f"{GRID_KEY}_{column}", [])
            st.rerun()
        if st.button("Note for triage", key=f"flagbtn_{column}"):
            open_triage(column, picked, names, [_example(cube, spec, measure, column, v) for v in picked])
        if st.button("Clear", key=f"clearbtn_{column}", type="tertiary"):
            ui.set_checked(f"{GRID_KEY}_{column}", [])
            st.rerun()


def _example(cube, spec, measure, column, value) -> dict:
    rows = cube.filtered(replace(spec, filters={**spec.filters, "flow": measure, column: value}, include_hidden=True, limit=1))
    if rows.empty:
        return {}
    first = rows.iloc[0]
    return {"tier1": first.get("tier1"), "tier2": first.get("tier2"), "pfc_detailed": first.get("pfc_detailed"),
            "merchant_name": first.get("merchant")}


# -- hierarchy ------------------------------------------------------------------
def _nothing_visible_under(rows: pd.DataFrame, root: list) -> bool:
    focused = _drill_filter(rows, root)
    return focused.empty or bool(focused["hidden"].all())


def _drill_filter(rows: pd.DataFrame, root: list) -> pd.DataFrame:
    out = rows
    for i, v in enumerate(root):
        out = out[out[CATEGORY_LEVELS[i]] == v]
    return out


def _hierarchy(cube: Cube, spec: GroupingSpec, kind: str) -> None:
    rows = cube.filtered(replace(spec, filters={**spec.filters, "flow": "spend"}, include_hidden=True))
    root: list = st.session_state.get(ROOT_KEY) or []
    if root and _nothing_visible_under(rows, root):
        root = st.session_state[ROOT_KEY] = []
    _breadcrumb(root)
    under = _drill_filter(rows, root)
    visible, hidden = under[~under["hidden"]], under[under["hidden"]]
    levels = CATEGORY_LEVELS[len(root):]
    nodes, paths = hierarchy_nodes(visible, levels[:CHART_LEVELS], root) if levels else ([], [])
    with st.container(key="pad_hierarchy"):
        if nodes:
            event = ui.chart("spend_hierarchy", kind.lower(), height=460, nodes=nodes, label="Spending by category, then subcategory")
            if event and event["type"] == "pick":
                _go_to(paths[int(event["id"])])
                st.rerun()
        else:
            ui.note("This is the deepest level. Its charges are listed below." if not levels else "Nothing to draw here.")
    if len(hidden):
        names = ", ".join(sorted(category_name(n) for n in hidden["tier1"].unique()))
        ui.note(f"Hidden, not drawn: {names}, {usd(hidden['spend'].sum())}")


def _go_to(path: list) -> None:
    st.session_state[ROOT_KEY], st.session_state[LEVEL_KEY], st.session_state[CELL_KEY] = path, None, None


def _breadcrumb(root: list) -> None:
    crumbs = ["All", *(_disp(CATEGORY_LEVELS[i], v) for i, v in enumerate(root))]
    with st.container(key="crumbs", horizontal=True, gap="small", vertical_alignment="center"):
        for i, name in enumerate(crumbs):
            st.button(md_text(name), key=f"crumb_{i}", type="tertiary", disabled=i == len(crumbs) - 1, on_click=_go_to, args=(root[:i],))
        if root:
            st.button("Zoom out", key="zoom_out", on_click=_go_to, args=(root[:-1],))


def hierarchy_nodes(rows: pd.DataFrame, levels: list[str], root: list) -> tuple[list[dict], list[list]]:
    """The parts of a treemap or wheel under ``root``, and the full category path of each,
    which carries raw values so that a press resolves to rows. A label is for reading only."""
    totals: dict[tuple, float] = {}
    # A part cannot be negative and a parent must equal its children, so refunds net at the
    # merchant and one that nets to zero or below is left out before parents are summed.
    leaves = rows.groupby([*levels, "merchant"] if "merchant" not in levels else levels, dropna=False)["spend"].sum().reset_index()
    for record in leaves[leaves["spend"] > 0].to_dict("records"):
        path: list = []
        for column in levels:
            value = record[column]
            if value is None or value == "" or (isinstance(value, float) and pd.isna(value)):
                break
            path.append(value)
            totals[tuple(path)] = totals.get(tuple(path), 0.0) + float(record["spend"])
    # Hue follows the first level that splits. Necessity has two values, which would paint
    # everything in two colours, so it never carries it.
    hue_depth = 2 if levels[0] == "tier0" and len(levels) > 1 else 1
    while hue_depth < len(levels) and sum(len(k) == hue_depth for k in totals) == 1:
        hue_depth += 1
    hues = sorted((k for k in totals if len(k) == hue_depth), key=lambda k: -totals[k])
    token = {k: theme.series_token(i) for i, k in enumerate(hues)}
    order = {path: str(i) for i, path in enumerate(totals)}
    nodes = [{"id": order[path], "parent": order.get(path[:-1]), "value": round(value, 2), "label": _disp(levels[len(path) - 1], path[-1]),
              "token": token[path[:hue_depth]] if len(path) >= hue_depth else theme.series_token(len(theme.SERIES))}
             for path, value in totals.items()]
    return nodes, [[*root, *path] for path in totals]


# -- the charges ------------------------------------------------------------------
def _charges_panel(cube: Cube, bar: Bar, spec: GroupingSpec, text: str, least: float) -> None:
    transfers_only, pending_only = bool(st.session_state.get("txn_transfers")), bool(st.session_state.get("txn_pending"))
    budget_cat, level = st.session_state.get(BUDGET_KEY), st.session_state.get(LEVEL_KEY)
    cell, root = st.session_state.get(CELL_KEY), st.session_state.get(ROOT_KEY) or []
    # A budget line can hold rows outside the flow shown, such as money in.
    filters = {k: v for k, v in spec.filters.items() if not ((transfers_only or budget_cat) and k == "flow")}
    rows = cube.filtered(replace(spec, filters=filters, include_hidden=True))
    if transfers_only:
        rows = unclassified_transfers(rows)
    options = sorted(rows["tier1"].dropna().unique())
    out = _drill_filter(rows, root)
    if text:
        out = search(out, text)
    if budget_cat:
        line = out["budget_cat"].fillna("")
        out = out[(line == budget_cat) | ((line == "") & (budget_cat == NO_LINE) & (out["flow"] == "spend"))]
    if level:
        out = out[out[level[0]] == level[1]]
    if cell:
        out = out[out["date_resolved"].str[:10].between(cell[0], cell[1])]
    cats = [c for c in st.session_state.get("txn_cats") or [] if c in options]
    if cats:
        out = out[out["tier1"].isin(cats)]
    if least:
        out = out[out["abs_amount"] >= least]
    if pending_only:
        out = out[out["review_pending"].fillna(False).astype(bool)]

    chips = _narrowing(root, level, cell, text, cats, least, budget_cat, transfers_only, pending_only)
    title = " › ".join(_disp(CATEGORY_LEVELS[i], v) for i, v in enumerate(root)) or (_disp(*level) if level else "Transactions")
    counted = out[~out["hidden"]]
    held = f"{len(counted):,}, {usd(net_amount(counted)) if len(counted) else '$0'}"
    if len(out) > len(counted):
        held += f", and {len(out) - len(counted):,} left out of totals"
    with ui.panel("transactions", title, held) as panel:
        with panel.tools.popover(f"Category **{len(cats) or 'All'}**", key="drop_txn_cats"):
            st.multiselect("Category", options, key="txn_cats", placeholder="All", format_func=category_name)
        only = " and ".join(n for n, on in (("suggestions", pending_only), ("transfers", transfers_only)) if on)
        with panel.tools.popover(f"Only **{only.capitalize() or 'All'}**", key="drop_txn_only"):
            st.checkbox("With a suggestion waiting", key="txn_pending")
            st.checkbox("Transfers nobody has sorted", key="txn_transfers",
                        help="A transfer is left out of the budget until you say what it was. This ignores the Flow filter.")
        panel.tools.toggle("Reasons", key="txn_detail", help="Adds who set each category, the bank's code and its confidence.", persist_state="session")
        panel.tools.download_button("CSV", lambda: sanitize_for_csv(out[[c for c in _EXPORT_COLS if c in out.columns]]).to_csv(index=False),
                                    file_name="transactions.csv", mime="text/csv", key="txn_csv", type="tertiary", on_click="ignore")
        _bulk_bar(out, chips, root, text)
        columns = ["date", "amount", "merchant", "budget", "category", "sub", "person", "account"]
        if out["budget_note"].fillna("").ne("").any():
            columns.append("note")
        columns += ["text", *(DETAIL if st.session_state.get("txn_detail") else []), "fix"]
        charges(out, LIST_KEY, columns, newest=bar.archive_end, check=True, maxh=640, rh=25,
                empty="No charges match. Widen the period or clear a filter.")


def _narrowing(root, level, cell, text, cats, least, budget_cat, transfers_only, pending_only) -> list[tuple[str, str, Any]]:
    """What narrows the list: its name, the state that holds it, and that state when clear."""
    period = st.session_state.get(PERIOD_KEY)
    return [chip for on, chip in (
        (period, (period[2] if period else "", PERIOD_KEY, None)),
        (budget_cat, (f"Budget: {category_name(budget_cat)}", BUDGET_KEY, None)),
        (level, (_disp(*level) if level else "", LEVEL_KEY, None)),
        (root, (" › ".join(_disp(CATEGORY_LEVELS[i], v) for i, v in enumerate(root)), ROOT_KEY, [])),
        (cell, (cell[2] if cell else "", CELL_KEY, None)),
        (text, (f"“{text}”", "txn_search", "")),
        (cats, (", ".join(map(category_name, cats)), "txn_cats", [])),
        (least, (f"At least {usd(least)}", "txn_min", 0.0)),
        (pending_only, ("With a suggestion", "txn_pending", False)),
        (transfers_only, ("Unsorted transfers", "txn_transfers", False)),
    ) if on]


def _bulk_bar(out: pd.DataFrame, chips: list, root: list, text: str) -> None:
    """What narrows the list, each part with its own way out, and one edit for many rows."""
    shown = set(out["transaction_id"].astype(str))
    ticked = [i for i in ui.checked(LIST_KEY) if i in shown]
    if not chips and not ticked:
        return

    def clear(key: str, empty) -> None:
        st.session_state[key] = empty

    with st.container(key="pad_narrowing", horizontal=True, vertical_alignment="center", gap="small"):
        for label, key, empty in chips:
            st.button(f"{md_text(label)} ×", key=f"chip_{key}", on_click=clear, args=(key, empty), help="Clear this filter")
        if root:
            column, value = CATEGORY_LEVELS[len(root) - 1], root[-1]
            if st.button("Show in totals" if state.is_hidden(column, value) else "Leave out of totals", key="hide_drill", type="tertiary"):
                state.toggle_hidden(column, value, _disp(column, value))
                st.rerun()
        if len(out) and st.button(f"Set budget line for {plural(len(ticked or out), 'charge')}", key="txn_budget_open", type="tertiary"):
            open_bulk(ticked or list(shown), text)

