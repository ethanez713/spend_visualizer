"""Budget: each category against its monthly goal, this month and on average.

Actuals come from one of two sources, both reduced to the same category x month pivot
before anything is drawn:
  - the budget model (``budget_model.py``): every filter applies, and an edit made in the
    app shows at once; or
  - an external pre-categorized ledger CSV, when ``budget.ledger_csv`` is set: the
    converter's output, offered beside the model while the two are compared.
"""
from __future__ import annotations

import functools
from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

import budget_edits
import legacy
import manual_edits
import page_nav
import state
import theme
import ui
from budget_model import explain as explain_budget_model
from budget_table import (apply_offsets, historic_detail, historic_summary, known_categories,
                          monthly_grid, split_projects, yearly_averages)
from config_io import COMPLETE_MONTHS, MONTHS_WITH_DATA, Budget, Offset
from cube import Cube, GroupingSpec
from ledger import load_ledger, monthly_pivot as ledger_monthly_pivot
from periods import CUSTOM, add_months, averaging_months, month_end, month_span, preset_range
from ui.bar import MONTH_KEY, Bar
from ui.dialogs import dialog
from viz import category_name, num, pct, plural, sanitize_for_csv, signed, usd
from views._goals import open_goals
from views._widgets import save_and_rerun

LEDGER_SOURCE, MODEL_SOURCE = "Converter ledger", "Budget model"
AVERAGING_LABELS = {COMPLETE_MONTHS: "whole months", MONTHS_WITH_DATA: "months with data"}
# Paid one time a month, so a day's share of the budget is also told without them.
PAID_ONCE = ["Rent", "Mortgage"]
SPARK_MONTHS = 10
# The bars run past the goal, so that how far over is seen.
BAR_MAX = 130
TAIL_SERIES = "Everything else"


def _model_pivot(cube: Cube, spec: GroupingSpec) -> pd.DataFrame:
    """Budget spend by category and month. The sidebar's flow filter does not apply: what
    counts is decided by the budget model and the household's budget edits."""
    monthly = cube.rollup(
        GroupingSpec(
            group_by=["budget_cat", "month"],
            filters={k: v for k, v in spec.filters.items() if k != "flow"},
            date_from=spec.date_from, date_to=spec.date_to,
            measures=["budget_amount"], order_by=None, include_hidden=True,
        )
    ).dropna(subset=["budget_cat"])
    if monthly.empty:
        return pd.DataFrame()
    return monthly.pivot_table(index="budget_cat", columns="month", values="budget_amount",
                               aggfunc="sum").fillna(0.0)


def offset_source_pivot(cube: Cube, spec: GroupingSpec, sources: list[str]) -> pd.DataFrame:
    """The offset source rows from the archive, with the filters a ledger honours, for a
    ledger that has no such rows of its own."""
    person_only = {k: v for k, v in spec.filters.items() if k == "person"}
    pivot = _model_pivot(cube, replace(spec, filters=person_only))
    return pivot.loc[pivot.index.intersection(sources)] if not pivot.empty else pivot


def add_pivots(a: pd.DataFrame, b: pd.DataFrame) -> pd.DataFrame:
    return a.add(b, fill_value=0.0).fillna(0.0)


def without_sources(pivot: pd.DataFrame, offsets: list[Offset]) -> pd.DataFrame:
    return pivot.drop(index=[o.source for o in offsets], errors="ignore")


def _offset_targets(offsets: list[Offset]) -> str:
    return " and ".join(dict.fromkeys(target for o in offsets for target in o.spread))


def compare_averages(model: pd.DataFrame, ledger: pd.DataFrame, months: list[str],
                     window: int) -> pd.DataFrame:
    """Per-category trailing average from each source, for the categories where they
    differ by at least a dollar."""
    def avg(pivot):
        return _running_avg(pivot.reindex(columns=months, fill_value=0.0), window)
    a, b = avg(model), avg(ledger)
    rows = [{"Category": cat, MODEL_SOURCE: float(a.get(cat, 0.0)),
             LEDGER_SOURCE: float(b.get(cat, 0.0)),
             "Difference": float(a.get(cat, 0.0)) - float(b.get(cat, 0.0))}
            for cat in sorted(set(a.index) | set(b.index))]
    table = pd.DataFrame(rows, columns=["Category", MODEL_SOURCE, LEDGER_SOURCE, "Difference"])
    return table[table["Difference"].abs() >= 1].reset_index(drop=True)


@st.cache_data(show_spinner=False)
def _cached_ledger(path: str, cache_key: tuple):
    # `cache_key` (path + mtime/size) is a normal (hashed) param ON PURPOSE: it
    # must bust the cache when the ledger is regenerated. Underscore-naming it
    # would make cache_data skip it and pin the result to the first load forever
    # (the same trap app.py's `_config_signature` calls out).
    return load_ledger(path)


def _ledger_pivot(path: str, spec: GroupingSpec) -> pd.DataFrame:
    """Category × month pivot from the external ledger, honoring the filters it
    can (date range + person); see ledger.py for why the rest don't apply."""
    st_info = Path(path).stat()
    ledger = _cached_ledger(path, (path, st_info.st_mtime, st_info.st_size))
    return ledger_monthly_pivot(
        ledger,
        persons=spec.filters.get("person") or None,
        date_from=spec.date_from, date_to=spec.date_to,
    )


def _running_avg(pivot: pd.DataFrame, window: int) -> pd.Series:
    if pivot.empty:
        return pd.Series(dtype=float)
    last = sorted(pivot.columns)[-window:]
    return pivot[last].mean(axis=1)


def grid_months(pivot: pd.DataFrame) -> tuple[str, str]:
    """The first and last day of the months a Monthly grid row covers."""
    months = sorted(pivot.columns)
    return f"{months[0]}-01", month_end(date.fromisoformat(f"{months[-1]}-01")).isoformat()


def _ytd_avg(pivot: pd.DataFrame) -> pd.Series:
    """Average monthly spend across the latest calendar year present in the data."""
    if pivot.empty:
        return pd.Series(dtype=float)
    latest_year = max(m[:4] for m in pivot.columns)
    ytd_months = [m for m in pivot.columns if m.startswith(latest_year)]
    return pivot[ytd_months].mean(axis=1)


def _legacy_rows(cube: Cube) -> pd.DataFrame:
    """Imported sheet rows from before the archive's first transaction."""
    if not legacy.LEDGER.exists():
        return pd.DataFrame()
    info = legacy.LEDGER.stat()
    rows = _cached_ledger(str(legacy.LEDGER), (str(legacy.LEDGER), info.st_mtime, info.st_size))
    return legacy.before_coverage(rows, str(cube.df["date_resolved"].dropna().min()))


def _reaching_legacy(spec: GroupingSpec, rows: pd.DataFrame, preset: str) -> GroupingSpec:
    """Every period stops at the archive's first date, so a preset cannot reach the imported
    months; recompute its start from the oldest imported row. A custom range is the
    household's own and is left alone."""
    if rows.empty or preset == CUSTOM:
        return spec
    start, _ = preset_range(preset, date.fromisoformat(spec.bounds()[1]),
                            date.fromisoformat(rows["date"].min()))
    return replace(spec, date_from=str(start))


def _add_legacy(pivot: pd.DataFrame, rows: pd.DataFrame, spec: GroupingSpec) -> pd.DataFrame:
    if rows.empty:
        return pivot
    extra = ledger_monthly_pivot(rows, persons=spec.filters.get("person") or None,
                                 date_from=spec.date_from, date_to=spec.date_to)
    if extra.empty:
        return pivot
    return extra if pivot.empty else add_pivots(pivot, extra)


def _goals_by_year(budget: Budget, years: list[str]) -> dict[str, dict[str, float]]:
    imported = legacy.load_goals()
    goals = {}
    for year in years:
        computed = {c: budget.goal(c, int(year)) for c in budget.goal_categories()}
        goals[year] = imported.get(int(year)) or {c: g for c, g in computed.items() if g is not None}
    return goals


@dataclass
class Actuals:
    """Where the page's spending comes from, and what is left out of or added to it."""
    cube: Cube
    budget: Budget
    ledger_csv: str | None
    net_offsets: bool
    extras: pd.DataFrame

    def pivot(self, spec: GroupingSpec) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
        """Category x month without the projects, the projects, and the offset sources that
        had no rows to spread."""
        offsets = self.budget.offsets
        missing: list[str] = []
        pivot = (_ledger_pivot(self.ledger_csv, spec) if self.ledger_csv
                 else _add_legacy(_model_pivot(self.cube, spec), self.extras, spec))
        if self.net_offsets:
            if self.ledger_csv:
                pivot = add_pivots(pivot, offset_source_pivot(self.cube, spec, [o.source for o in offsets]))
            pivot, missing = apply_offsets(pivot, offsets)
        else:
            pivot = without_sources(pivot, offsets)
        rest, projects = split_projects(pivot, self.budget.projects)
        return rest, projects, missing


def render(cube: Cube, bar: Bar, budget: Budget, window: int) -> None:
    month = bar.month_stepper()
    bar.person()
    bar.period()
    bar.facets()
    bar.find("find_from_budget", submit=lambda text: page_nav.open_spending(search=text))
    bar.gap()
    if bar.box.button("Amounts", key="open_goals"):
        open_goals(month.year)
    with st.container(key="content"):
        if not any(budget.goal(c, month.year) is not None for c in budget.goal_categories()):
            ui.attention("No monthly goals yet", "Set what each category may cost a month to compare it with what is spent.")
            with st.container(key="pad_no_goals"):
                if st.button("Set goals", key="first_goals", type="primary"):
                    open_goals(month.year)
            return
        _page(cube, bar, budget, window, month)


@dataclass
class Sources:
    """What the page's controls make of the ledger, the imported history and the averaging."""
    actuals: Actuals
    ledger_csv: str | None
    ledger_present: bool
    imported: pd.DataFrame
    adjusted: pd.DataFrame
    averaging: str

    def months(self, spec: GroupingSpec, pivot: pd.DataFrame) -> list[str]:
        return averaging_months(*spec.bounds(), list(pivot.columns)) if self.averaging == COMPLETE_MONTHS else sorted(pivot.columns)


def _sources(cube: Cube, budget: Budget) -> Sources:
    ledger_csv = budget.resolved_ledger_csv
    ledger_present = bool(ledger_csv and Path(ledger_csv).exists())
    use_ledger = ledger_present and (st.session_state.get("budget_source") or LEDGER_SOURCE) == LEDGER_SOURCE
    net_offsets = bool(budget.offsets) and st.session_state.get("budget_offsets", budget.offsets_enabled)
    imported = _legacy_rows(cube)
    adjusted = pd.DataFrame() if use_ledger else budget_edits.adjustment_rows()
    present = [frame for frame in (imported, adjusted) if not frame.empty]
    extras = pd.concat(present, ignore_index=True) if present else pd.DataFrame()
    return Sources(Actuals(cube, budget, ledger_csv if use_ledger else None, net_offsets, extras), ledger_csv, ledger_present, imported, adjusted,
                   st.session_state.get("budget_averaging") or budget.averaging)


def latest_averages(cube: Cube, budget: Budget, window: int, spec: GroupingSpec) -> pd.Series:
    """What each category costs a month lately, as the page's own average has it."""
    sources = _sources(cube, budget)
    pivot = sources.actuals.pivot(spec)[0]
    return pd.Series(dtype=float) if pivot.empty else _running_avg(pivot.reindex(columns=sources.months(spec, pivot), fill_value=0.0), window)


def _page(cube: Cube, bar: Bar, budget: Budget, window: int, month: date) -> None:
    sources = _sources(cube, budget)
    actuals, ledger_csv, ledger_present = sources.actuals, sources.ledger_csv, sources.ledger_present
    imported, adjusted, averaging = sources.imported, sources.adjusted, sources.averaging
    use_ledger, net_offsets, extras = actuals.ledger_csv is not None, actuals.net_offsets, actuals.extras

    chosen = bar.spec()
    spec = chosen if use_ledger else _reaching_legacy(chosen, imported, bar.preset)
    pivot, projects, missing = actuals.pivot(spec)
    recent = replace(spec, date_from=str(add_months(month, 1 - SPARK_MONTHS)), date_to=str(bar.anchor))
    lately = actuals.pivot(recent)[0]
    months = sources.months(spec, pivot)
    table = _summary(pivot, lately, budget, months, window, month)

    _figures(table, bar, month, window)
    notes = _notes(use_ledger, imported, adjusted, [] if use_ledger else missing, table, months, averaging,
                   f"The ledger {ledger_csv} is missing, so the budget model is used. Run the pipeline to write it again."
                   if ledger_csv and not ledger_present else "")
    _categories(table, lately, bar, budget, month, window, ledger_present, notes, averaging)
    left, right = st.columns([818, 402])
    with left:
        _months_chart(pivot, budget, bar, window)
    with right:
        _beside(cube, bar, budget, projects, adjusted, use_ledger, spec, table, pivot, window, net_offsets)
    _months_table(cube, budget, actuals, spec, chosen, pivot, months, extras, window, ledger_csv if ledger_present else None, bar)


def _summary(pivot: pd.DataFrame, lately: pd.DataFrame, budget: Budget, months: list[str], window: int, month: date) -> pd.DataFrame:
    """One row a category, furthest over its goal first."""
    averaged = pivot.reindex(columns=months, fill_value=0.0) if not pivot.empty else pivot
    avg, ytd = _running_avg(averaged, window), _ytd_avg(averaged)
    key = f"{month:%Y-%m}"
    now = lately[key] if key in lately.columns else pd.Series(dtype=float)
    rows = []
    for cat in sorted({*avg.index, *now.index, *budget.goal_categories()}):
        goal, a, y, n = budget.goal(cat, month.year), float(avg.get(cat, 0.0)), float(ytd.get(cat, 0.0)), float(now.get(cat, 0.0))
        if goal is None and not any(abs(v) >= .005 for v in (a, y, n)):
            continue
        rows.append({"category": cat, "now": n, "goal": goal, "year": y, "avg": a, "used": a / goal * 100.0 if goal else None,
                     "hidden": state.is_hidden("tier1", cat)})
    table = pd.DataFrame(rows, columns=["category", "now", "goal", "year", "avg", "used", "hidden"])
    table[["goal", "used"]] = table[["goal", "used"]].astype(float)
    table["year_name"] = max([m[:4] for m in averaged.columns], default=str(month.year))
    return table.sort_values(["used", "avg"], ascending=False, na_position="last", kind="stable").reset_index(drop=True)


def _figures(table: pd.DataFrame, bar: Bar, month: date, window: int) -> None:
    shown = table[~table["hidden"]]
    days, today = monthrange(month.year, month.month)[1], bar.anchor.day
    left_days = days - today
    spent, goal, avg = (float(shown[c].sum()) for c in ("now", "goal", "avg"))
    once = shown[shown["category"].isin(PAID_ONCE)]
    once_name = "without " + " and ".join(c.lower() for c in once["category"])
    others = shown.drop(once.index)
    left = goal - spent

    def average(name: str, drop: list[str]) -> dict | None:
        part = shown[~shown["category"].isin(drop)]
        if len(part) == len(shown):
            return None
        cost, target = float(part["avg"].sum()) * 12, float(part["goal"].sum()) * 12
        return ui.figure(name, usd(cost), f"goal {usd(target)}", _tone(cost - target), tip="A year at the average rate.")

    ui.figures("budget_figures", [
        ui.figure("Spent", usd(spent), f"of {usd(goal)}"),
        ui.figure("Left" if left >= 0 else "Over", usd(abs(left)), plural(left_days, "day") if left_days else "month over", "" if left >= 0 else "bad"),
        ui.figure("A day so far" if left_days else "A day", usd(spent / today),
                  f"{usd(float(others['now'].sum()) / today)} {once_name}" if len(once) else ""),
        ui.figure("A day left", usd(max(left, 0) / left_days),
                  f"{usd(max(float((others['goal'].fillna(0)).sum() - others['now'].sum()), 0) / left_days)} {once_name}" if len(once) else "",
                  "good" if left > 0 else "bad") if left_days else None,
        ui.figure("Monthly average", usd(avg), f"{usd(abs(avg - goal))} {'over' if avg > goal else 'under'}", _tone(avg - goal), tip=f"The last {window} averaged months."),
        ui.figure("A year at this rate", usd(avg * 12), f"goal {usd(goal * 12)}", _tone(avg - goal)),
        average("Less mortgage", ["Mortgage"]),
        average("Less mortgage and home", ["Mortgage", "House"]) if "House" in set(shown["category"]) else None,
    ], label=f"Budget for {month:%B %Y}")


def _tone(over: float) -> str:
    return "bad" if over > .5 else "good"


def _notes(use_ledger, imported, adjusted, missing, table, months, averaging, ledger_missing: str) -> list[tuple[str, str]]:
    notes: list[tuple[str, str]] = [(ledger_missing, "bad")] if ledger_missing else []
    if use_ledger:
        notes.append(("From the converter ledger, which only the dates and the person narrow.", ""))
    if not use_ledger and not imported.empty:
        notes.append((f"Spending to {imported['date'].max()} is imported Sheet history, which only the dates and the person narrow.", ""))
    if not adjusted.empty:
        notes.append((f"{plural(len(adjusted), 'manual adjustment')} counted, narrowed by the dates and the person only.", ""))
    for source in missing:
        notes.append((f"No {source} rows in this period, so nothing is taken off the categories it offsets.", ""))
    if table["hidden"].any():
        notes.append((f"Left out of the totals: {', '.join(map(category_name, table.loc[table['hidden'], 'category']))}", ""))
    if any(rule["dim"] != "tier1" for rule in state.hidden_rules()):
        notes.append(("Other things you left out, such as a merchant, still count here.", ""))
    return notes


def _categories(table, lately, bar, budget, month, window, ledger_present, notes, averaging) -> None:
    days, today = monthrange(month.year, month.month)[1], bar.anchor.day
    day = today / days * 100 if today < days else None
    key = ui.legend([("box", "accent", f"{month:%B}"), *([("bar", "ink", f"day {today}")] if day else []), ("ring", "bad", f"{window}-month average")])
    spark = [f"{add_months(month, i):%Y-%m}" for i in range(1 - SPARK_MONTHS, 1)]
    spark = [m for m in spark if m >= min(lately.columns, default=spark[0])]
    shown = table[~table["hidden"]]

    def cells(row) -> dict:
        total = row is None
        def value(column: str) -> float:
            return float(shown[column].sum()) if total else float(row[column])
        now, goal, avg, year = value("now"), value("goal"), value("avg"), value("year")
        has_goal = goal == goal and goal > 0
        used = avg / goal * 100 if has_goal else None
        tone = "" if used is None else "bad" if used > 100.5 else "good"
        history = lately.reindex(shown["category"]).fillna(0.0).sum() if total else (
            lately.loc[row["category"]] if row["category"] in lately.index else pd.Series(dtype=float))
        out = {
            "name": ui.cell("Total" if total else category_name(row["category"]), go=not total),
            "now": ui.cell(num(now), bold=True, s=now), "year": ui.cell(num(year), tone="" if total else "muted", s=year),
            "avg": ui.cell(num(avg), s=avg),
            "spark": {"l": [round(max(0.0, float(history.get(m, 0.0))), 2) for m in spark], "open": True, "s": float(history.sum())},
        }
        if goal != goal:
            return out | {"goal": ui.cell("none", tone="muted", s=-1), "used": ui.cell("\u2013", tone="muted", s=-1)}
        left = goal - now
        out |= {"goal": ui.cell(num(goal), tone="" if total else "muted", s=goal), "left": ui.cell(num(left), tone="bad" if left < -.5 else "", s=left),
                "diff": ui.cell(signed(avg - goal), tone=tone, s=avg - goal)}
        if has_goal:
            out["used"] = ui.cell(pct(used), tone=tone, bold=True, s=used)
            out["bar"] = {"p": now / goal * 100, "max": BAR_MAX, "day": day, "ring": used, "rt": "bad" if tone == "bad" else "", "s": now / goal,
                          "t": "bad" if now > goal + .5 else "", "tip": f"{month:%B}: {pct(now / goal * 100)} of the goal\n{window}-month average: {pct(used)}"}
        return out

    year_name = table["year_name"].iloc[0] if len(table) else str(month.year)
    columns = [ui.col("name", "Category", 142, stick=True), ui.col("now", f"{month:%B}", 74, "r"), ui.col("goal", "Goal", 62, "r"), ui.col("left", "Left", 66, "r"),
               ui.col("bar", f"0 to {BAR_MAX}% of goal", None, min=180, kind="bullet"), ui.col("year", f"{year_name} avg", 74, "r"),
               ui.col("avg", f"{window}-mo avg", 78, "r"), ui.col("used", "% of goal", 78, "r", tip=f"The {window}-month average against the goal."),
               ui.col("diff", "Avg diff", 72, "r"), ui.col("spark", plural(len(spark), "month"), 122, kind="spark")]
    with ui.panel("budget_categories", "Categories, furthest over first", keys=key) as panel:
        _source_controls(panel, budget, ledger_present, averaging)
        rows = [{"id": r["category"], "name": category_name(r["category"]), "c": cells(r), "dim": bool(r["hidden"])} for r in table.to_dict("records")]
        event = ui.table("budget_pick", columns, rows, total=cells(None), label="Budget by category", pick=True, rh=33)
        for text, tone in notes:
            ui.note(text, tone)
    if event and event["type"] == "pick":
        page_nav.open_spending(budget_cat=event["id"])


def _source_controls(panel, budget: Budget, ledger_present: bool, averaging: str) -> None:
    with panel.tools.popover(f"Average **{AVERAGING_LABELS[averaging]}**", key="drop_budget_averaging"):
        st.radio("Average over", list(AVERAGING_LABELS), index=list(AVERAGING_LABELS).index(averaging), key="budget_averaging",
                 format_func=lambda a: AVERAGING_LABELS[a].capitalize(), persist_state="session",
                 help="Whole months leaves out a month the period only clips. Months with data counts it.")
    if ledger_present:
        source = st.session_state.get("budget_source") or LEDGER_SOURCE
        with panel.tools.popover(f"Actuals **{source.lower()}**", key="drop_budget_source"):
            st.radio("Actuals from", [LEDGER_SOURCE, MODEL_SOURCE], key="budget_source", help=explain_budget_model(), persist_state="session")
    if budget.offsets:
        panel.tools.toggle("Net payment apps", value=budget.offsets_enabled, key="budget_offsets", persist_state="session",
                           help=f"Money received through payment apps is taken off {_offset_targets(budget.offsets)}, as the household's Sheet does.")


def _months_chart(pivot: pd.DataFrame, budget: Budget, bar: Bar, window: int) -> None:
    visible = pivot.loc[[c for c in pivot.index if not state.is_hidden("tier1", c)]].T.sort_index() if not pivot.empty else pivot
    series = _fold_tail(visible, len(theme.SERIES)) if len(visible) else visible
    tokens = {c: theme.series_token(len(theme.SERIES)) if c == TAIL_SERIES else theme.series_token(i) for i, c in enumerate(series.columns)}
    key = ui.legend([("box", tokens[c], category_name(c)) for c in series.columns]
                    + ([("line", "ink", f"{window}-month average")] if len(visible) else []))
    with ui.panel("budget_months", "By month", keys=key, stretch=True):
        if visible.empty:
            ui.note("No spending in this period.")
            return
        months = list(series.index)
        dates = [date.fromisoformat(f"{m}-01") for m in months]
        years = dates[0].year != dates[-1].year
        roll = visible.sum(axis=1).rolling(min(window, len(visible)), min_periods=1).mean()
        with st.container(key="pad_budget_months"):
            event = ui.chart("budget_stack", "stack", height=262, label="Budget spending by month, stacked by category",
                             cats=[f"{d:%b %y}" if years and d.month == 1 else f"{d:%b}" for d in dates], full=[f"{d:%B %Y}" for d in dates], pick=months,
                             series=[{"name": category_name(c), "token": tokens[c], "values": [round(float(v), 2) for v in series[c]]}
                                     for c in series.columns],
                             goal=sum(g for c in budget.goal_categories() if (g := budget.goal(c, dates[-1].year)) and not state.is_hidden("tier1", c)) or None,
                             average=[round(float(v), 2) for v in roll], average_name=f"{window}-month average")
        if event and event["type"] == "pick":
            st.session_state[MONTH_KEY] = date.fromisoformat(f"{event['id']}-01")
            st.rerun()


def _beside(cube, bar, budget, projects, adjusted, use_ledger, spec, table, pivot, window, net_offsets) -> None:
    """What the monthly totals leave out or add by hand, and the two exports."""
    rows = [{"id": f"project:{p['Project']}", "name": p["Project"], "c": {
        "name": ui.cell(p["Project"], go=True), "spent": ui.cell(num(p["Spent"]), s=p["Spent"]), "aside": ui.cell(num(p["Earmark"]), s=p["Earmark"] if p["Earmark"] == p["Earmark"] else -1),
        "left": ui.cell(num(p["Left"]), tone="bad" if p["Left"] < 0 else "", tip=f"{pct(p['% used'])} used" if p["% used"] == p["% used"] else "")}}
        for p in projects.to_dict("records")]
    if not use_ledger:
        total = float(adjusted["spend"].sum()) if not adjusted.empty else 0.0
        rows.append({"id": "adjustments", "name": "Manual adjustments", "c": {
            "name": ui.cell(f"Manual adjustments, {len(adjusted):,}" if len(adjusted) else "Manual adjustments", go=True), "spent": num(total), "aside": "\u2013", "left": "\u2013"}})
    if budget.offsets:
        sources = offset_source_pivot(cube, spec, [o.source for o in budget.offsets])
        rows.append({"id": f"offset:{budget.offsets[0].source}", "name": "Payment apps", "c": {
            "name": ui.cell("Money via payment apps" if net_offsets else "Money via payment apps, not netted", go=True),
            "spent": num(float(sources.to_numpy().sum()) if not sources.empty else 0.0), "aside": "\u2013", "left": "\u2013"}})
    with ui.panel("budget_beside", "Projects and adjustments", stretch=True):
        event = ui.table("budget_projects", [ui.col("name", "Name", None, min=150), ui.col("spent", "Spent", 62, "r"), ui.col("aside", "Set aside", 72, "r"), ui.col("left", "Left", 62, "r")],
                         rows, label="Projects and adjustments", pick=True, rh=29, maxh=230, empty="No projects")
        if event and event["type"] == "pick":
            kind, _, name = event["id"].partition(":")
            if kind == "adjustments":
                open_adjustments(known_categories(budget, pivot.index), spec.bounds()[1])
            else:
                page_nav.open_spending(budget_cat=name)
        with st.container(key="pad_budget_csv", horizontal=True, gap="small"):
            exported = table[["category", "now", "goal", "year", "avg", "used"]].assign(diff=table["avg"] - table["goal"]).rename(columns={
                "category": "Category", "now": f"{bar.month:%Y-%m}", "goal": "Goal", "year": f"{bar.month.year} avg", "avg": f"{window}mo Avg", "used": "% of Goal", "diff": "Budget Diff"})
            _csv("Summary CSV", exported, "budget_vs_actual.csv")
            if not pivot.empty:
                _csv("Monthly grid CSV", pivot.round(2).rename_axis("Category").reset_index(), "budget_monthly_grid.csv")


def _csv(label: str, frame: pd.DataFrame, name: str) -> None:
    """Raw numbers, so that a Sheet they are pasted into can add them up."""
    st.download_button(label, lambda: sanitize_for_csv(frame).to_csv(index=False), file_name=name, mime="text/csv", key=name, on_click="ignore")


@dialog("Manual adjustments")
def open_adjustments(categories: list[str], last_day: str) -> None:
    """Budget rows that are not bank transactions."""
    entries = list(reversed(budget_edits.adjustments()))
    ui.note("A gift toward a trip, or spending the bank does not show. Money out is positive, money back negative. Counts on this page only.")
    event = ui.table("adjustments", [ui.col("date", "Date", 88), ui.col("text", "Description", None, min=130), ui.col("cat", "Budget line", 116), ui.col("amount", "Amount", 84, "r"),
                                     ui.col("who", "Person", 90), ui.col("note", "Note", 110), ui.col("x", "", 66, "r", kind="acts", sort=False)],
                     [{"id": e["id"], "name": e["set"]["description"], "c": {
                         "date": e["set"]["date"], "text": e["set"]["description"], "cat": category_name(e["set"]["budget_category"]), "amount": ui.cell(f"{e['set']['amount']:+,.2f}", s=e["set"]["amount"]),
                         "who": e["set"].get("person") or "Shared", "note": e.get("note") or "", "x": [{"id": "revoke", "v": "Revoke", "t": "bad"}]}} for e in entries],
                     label="Manual adjustments", maxh=240, empty="No adjustments")
    if event and event["type"] == "act":
        save_and_rerun(functools.partial(manual_edits.revoke, event["id"]), "Revoked.")
    with st.form("budget_adjustment", clear_on_submit=True, border=False):
        c1, c2 = st.columns([1, 3])
        day = c1.date_input("Date", value=date.fromisoformat(last_day), key="adjust_date")
        description = c2.text_input("Description", key="adjust_description")
        c3, c4, c5 = st.columns([2, 1, 1])
        category = c3.selectbox("Budget line", categories, key="adjust_category", format_func=category_name)
        amount = c4.number_input("Amount", value=0.0, step=10.0, key="adjust_amount")
        people = st.session_state[page_nav.CUBE_KEY].distinct("person")
        person = c5.selectbox("Person", ["", *people], key="adjust_person", format_func=lambda p: p or "Shared")
        note = st.text_input("Note", key="adjust_note")
        if st.form_submit_button("Add", type="primary", key="adjust_submit"):
            save_and_rerun(lambda: budget_edits.append_edits([budget_edits.build_adjustment(
                day=day.isoformat(), description=description, category=category or "", amount=amount, person=person, note=note)]),
                "Adjustment saved. Revoke it in the same list.")


# -- every month, every year, and the two sources side by side -----------------------
def _months_table(cube, budget, actuals, spec, chosen, pivot, months, extras, window, ledger_csv, bar) -> None:
    views = ["Months", "Years"] + (["Model and ledger"] if ledger_csv else [])
    view = st.session_state.get("budget_table") or views[0]
    with ui.panel("budget_table", {"Months": "Category by month", "Years": "A month, on average, by year"}.get(view, "Where the model and the ledger differ")) as panel:
        panel.tools.segmented_control("Show", views, default=views[0], required=True, key="budget_table", label_visibility="collapsed", persist_state="session")
        if view == "Months":
            _by_month(pivot, months)
        elif view == "Years":
            _by_year(cube, budget, actuals, spec)
        elif ledger_csv:
            _compare_sources(cube, chosen, ledger_csv, window, budget.offsets)


def _by_month(pivot: pd.DataFrame, months: list[str]) -> None:
    grid = monthly_grid(pivot, months)
    if grid.empty:
        ui.note("No spending in this period.")
        return
    parts = [c for c in grid.columns if c not in ("Avg", "Annualized")]
    heads = {m: f"{date.fromisoformat(m + '-01'):%b %y}" if m[5:] == "01" or m == parts[0] else f"{date.fromisoformat(m + '-01'):%b}" for m in parts}

    def cells(name: str) -> dict:
        row = grid.loc[name]
        out = {m: ui.cell(num(row[m]) if abs(row[m]) >= .005 else "\u2013", s=float(row[m]), act=name != "Total" and abs(row[m]) >= .005,
                          tone="" if abs(row[m]) >= .005 else "muted") for m in parts}
        return out | {"name": ui.cell(name if name == "Total" else category_name(name), go=name != "Total"), "avg": ui.cell(num(row["Avg"]), bold=True, s=float(row["Avg"])),
                      "year": ui.cell(num(row["Annualized"]), s=float(row["Annualized"]))}

    names = [n for n in grid.index if n != "Total"]
    names.sort(key=lambda n: -float(grid.loc[n, "Avg"]))
    event = ui.table("budget_grid", [ui.col("name", "Category", None, min=142, stick=True), *(ui.col(m, heads[m], 64, "r") for m in parts),
                                     ui.col("avg", "Avg / mo", 74, "r"), ui.col("year", "A year", 76, "r")],
                     [{"id": n, "name": category_name(n), "c": cells(n)} for n in names], total=cells("Total"), label="Budget spending by category and month", pick=True, maxh=520)
    if event and event["type"] in ("pick", "cell"):
        first, last = grid_months(pivot if event["type"] == "pick" else pivot[[event["col"]]])
        page_nav.open_spending(budget_cat=event["id"], period=(first, last), period_label=month_span([first[:7], last[:7]]))


def _by_year(cube: Cube, budget: Budget, actuals: Actuals, spec: GroupingSpec) -> None:
    """What a month cost on average in each year, against that year's goals."""
    if actuals.ledger_csv:
        actuals = replace(actuals, ledger_csv=None, extras=_legacy_rows(cube))
    full = actuals.pivot(replace(spec, date_from=None, date_to=None))[0]
    yearly = yearly_averages(full)
    if yearly.empty:
        ui.note("No spending yet.")
        return
    goals = _goals_by_year(budget, list(yearly.columns))
    detail, summary = historic_detail(yearly, goals), historic_summary(yearly, goals).set_index("Year")

    def pair(year: str, actual: float, goal: float, bold: bool = False) -> dict:
        over = goal == goal and actual > goal + .5
        return {f"a{year}": ui.cell(num(actual), bold=bold, tone="bad" if over else "", s=actual),
                f"g{year}": ui.cell(num(goal) if goal == goal else "\u2013", tone="muted", s=goal if goal == goal else -1)}

    years = list(yearly.columns)
    rows = [{"id": c, "name": category_name(c), "c": {"name": category_name(c)} | {k: v for y in years for k, v in pair(y, float(r[f"{y} actual"]), float(r[f"{y} goal"])).items()}}
            for c, r in detail.iterrows()]
    total = {"name": ui.cell("With a goal", tip="Adds up the categories that had a goal that year.")}
    for y in years:
        total |= pair(y, float(summary.loc[y, "Actual"]), float(summary.loc[y, "Goal"]), True)
    ui.table("budget_years", [ui.col("name", "Category", None, min=142, stick=True)] + [c for y in years for c in (ui.col(f"a{y}", y, 74, "r"), ui.col(f"g{y}", f"{y} goal", 84, "r"))],
             rows, total=total, label="Monthly average by year", maxh=520)
    ui.note(". ".join(f"{y}: {pct(summary.loc[y, '% of goal'])} of goal, {usd(summary.loc[y, 'Actual (annualized)'])} a year against {usd(summary.loc[y, 'Goal (annualized)'])}"
                      for y in years if summary.loc[y, "Goal"]))


def _compare_sources(cube: Cube, spec: GroupingSpec, ledger_csv: str, window: int, offsets: list[Offset]) -> None:
    # The source rows are the archive's in both, so they are never a disagreement.
    model = without_sources(_model_pivot(cube, spec), offsets)
    ledger = without_sources(_ledger_pivot(ledger_csv, spec), offsets)
    months = averaging_months(*spec.bounds(), sorted(set(model.columns) | set(ledger.columns)))
    diff = compare_averages(model, ledger, months, window)
    if diff.empty:
        ui.note("They agree to the dollar in every category.")
        return
    ui.table("budget_compare", [ui.col("name", "Category", None, min=142), ui.col("model", MODEL_SOURCE, 120, "r"), ui.col("ledger", LEDGER_SOURCE, 130, "r"), ui.col("diff", "Difference", 100, "r")],
             [{"id": r["Category"], "c": {"name": category_name(r["Category"]), "model": ui.cell(num(r[MODEL_SOURCE]), s=r[MODEL_SOURCE]), "ledger": ui.cell(num(r[LEDGER_SOURCE]), s=r[LEDGER_SOURCE]),
                                          "diff": ui.cell(signed(r["Difference"]), s=r["Difference"], bold=True)}} for r in diff.to_dict("records")], label="Model and ledger")
    ui.note(f"The {window}-month average. Only the dates and the person narrow the ledger, so clear the other filters before reading a difference as a disagreement.")


def _fold_tail(piv: pd.DataFrame, keep: int) -> pd.DataFrame:
    """The `keep - 1` largest categories by total, plus one column summing the rest: past
    the palette every series would share the neutral and be told apart by nothing."""
    order = list(piv.sum().sort_values(ascending=False).index)
    if len(order) <= keep:
        return piv[order]
    head, tail = order[:keep - 1], order[keep - 1:]
    return piv[head].assign(**{TAIL_SERIES: piv[tail].sum(axis=1)})
