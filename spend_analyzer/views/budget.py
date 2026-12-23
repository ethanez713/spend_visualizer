"""Budget vs Actual view — the 2026 budget sheet (PLAN.md §14).

Compares each budget category's trailing monthly running-average spend against
its monthly goal, with %-of-goal and $ diff heatmaps and the derived cuts
(Total, Annualized, Less Mortgage, Less Mortgage & Home).

Actuals come from one of two sources, both reduced to the same category × month
pivot before rendering:
  - the budget model (``budget_model.py``): every filter applies, and an override
    made in the app shows at once; or
  - an external pre-categorized ledger CSV, when ``budget.ledger_csv`` is set —
    the converter's output, offered alongside the model while the two are compared.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import budget_edits
import page_nav
import legacy
import manual_edits
import state
import theme
from budget_model import explain as explain_budget_model
from budget_table import (apply_offsets, historic_detail, historic_summary, known_categories,
                          monthly_grid, split_projects, yearly_averages)
from config_io import COMPLETE_MONTHS, MONTHS_WITH_DATA, Budget, Offset
from cube import Cube, GroupingSpec
from periods import CUSTOM, averaging_months, month_end, month_span, preset_range
from ledger import load_ledger, monthly_pivot as ledger_monthly_pivot
from viz import sanitize_for_csv, style_table, table_height


LEDGER_SOURCE, MODEL_SOURCE = "Converter ledger", "Budget model"
AVERAGING_LABELS = {COMPLETE_MONTHS: "Complete months", MONTHS_WITH_DATA: "Months with data"}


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


def _reaching_legacy(spec: GroupingSpec, rows: pd.DataFrame) -> GroupingSpec:
    """The sidebar clamps every period to the archive's first date, so a preset cannot
    reach the imported months; recompute its start from the oldest imported row. A
    custom range is the user's own and is left alone."""
    preset = st.session_state.get("period_preset")
    if rows.empty or preset in (None, CUSTOM):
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
    return extra if pivot.empty else pivot.add(extra, fill_value=0.0)


def _adjustments_panel(cube: Cube, spec: GroupingSpec, categories: list[str]) -> None:
    items = budget_edits.adjustments()
    with st.expander(f"Manual adjustments · {len(items)}"):
        st.caption("Budget rows that are not bank transactions, such as a gift toward a trip "
                   "or a spending offset. Positive is money out, negative a credit. They count "
                   "in this tab only.")
        for entry in reversed(items):
            chosen = entry["set"]
            left, right = st.columns([5, 1])
            left.write(f"`{entry['id']}` · {chosen['date']} · **{md_text(chosen['description'])}** · "
                       f"{md_text(chosen['budget_category'])} · {chosen['amount']:+,.2f}"
                       + (f" · {md_text(chosen['person'])}" if chosen.get("person") else "")
                       + (f" — {md_text(entry['note'])}" if entry.get("note") else ""))
            if right.button("Revoke", key=f"revoke_adjust_{entry['id']}"):
                manual_edits.revoke(entry["id"])
                st.rerun()
        with st.form("budget_adjustment", clear_on_submit=True):
            c1, c2, c3 = st.columns([1, 3, 2])
            day = c1.date_input("Date", value=date.fromisoformat(spec.bounds()[1]), key="adjust_date")
            description = c2.text_input("Description", key="adjust_description")
            category = c3.selectbox("Budget category", categories, key="adjust_category")
            c4, c5, c6 = st.columns([1, 1, 3])
            amount = c4.number_input("Amount", value=0.0, step=10.0, key="adjust_amount")
            person = c5.selectbox("Person", ["", *cube.distinct("person")], key="adjust_person",
                                  format_func=lambda p: p or "Shared")
            note = c6.text_input("Note", key="adjust_note")
            if st.form_submit_button("Add adjustment", type="primary", key="adjust_submit"):
                try:
                    budget_edits.append_edits([budget_edits.build_adjustment(
                        day=day.isoformat(), description=description, category=category or "",
                        amount=amount, person=person, note=note)])
                except (ValueError, OSError) as e:
                    st.error(f"Could not save the adjustment: {e}")
                else:
                    st.toast("Adjustment saved. Revoke it here.")
                    st.rerun()


def _goals_by_year(budget: Budget, years: list[str]) -> dict[str, dict[str, float]]:
    imported = legacy.load_goals()
    goals = {}
    for year in years:
        computed = {c: budget.goal(c, int(year)) for c in budget.goal_categories()}
        goals[year] = imported.get(int(year)) or {c: g for c, g in computed.items() if g is not None}
    return goals


def _history(cube: Cube, spec: GroupingSpec, budget: Budget, rows: pd.DataFrame,
             net_offsets: bool) -> None:
    everything = replace(spec, date_from=None, date_to=None)
    full = _add_legacy(_model_pivot(cube, everything), rows, everything)
    full = apply_offsets(full, budget.offsets)[0] if net_offsets else without_sources(full, budget.offsets)
    full, _ = split_projects(full, budget.projects)
    yearly = yearly_averages(full)
    if yearly.shape[1] < 2:
        return
    goals = _goals_by_year(budget, list(yearly.columns))
    with st.expander("History by year"):
        st.caption("Monthly average per year over the months that year has spending, against "
                   "that year's goals; the summary counts only categories that had a goal.")
        summary = historic_summary(yearly, goals).set_index("Year")
        st.dataframe(style_table(summary, money_cols=["Actual", "Goal", "Actual (annualized)",
                                                      "Goal (annualized)"], pct_cols=["% of goal"]),
                     width="stretch")
        detail = historic_detail(yearly, goals)
        st.dataframe(style_table(detail, money_cols=list(detail.columns)), width="stretch",
                     height=table_height(len(detail)))


def render(cube: Cube, spec: GroupingSpec, budget: Budget, window: int) -> None:
    original_spec = spec
    st.subheader("Budget vs actual")
    if not budget.goal_categories():
        st.info("No `config/budget.yaml` found — add monthly goals to enable this view.")
        return

    ledger_csv = budget.resolved_ledger_csv
    ledger_present = bool(ledger_csv and Path(ledger_csv).exists())
    if ledger_csv and not ledger_present:
        st.warning(f"Configured budget ledger not found: `{ledger_csv}` — "
                   "using the budget model. Run the pipeline to (re)generate it.")
    use_ledger = ledger_present and st.radio(
        "Actuals from", [LEDGER_SOURCE, MODEL_SOURCE], horizontal=True,
        key="budget_source", help=explain_budget_model()) == LEDGER_SOURCE
    averaging = st.radio(
        "Average over", list(AVERAGING_LABELS), horizontal=True,
        index=list(AVERAGING_LABELS).index(budget.averaging),
        format_func=AVERAGING_LABELS.get, key="budget_averaging")
    net_offsets = False
    if budget.offsets:
        targets = _offset_targets(budget.offsets)
        net_offsets = st.toggle(f"Net payment-app income against {targets}",
                                value=budget.offsets_enabled, key="budget_offsets")
        st.caption(f"Money received through payment apps is spread over {targets}, "
                   "as the manual Sheet does.")
    imported = _legacy_rows(cube)
    adjusted = pd.DataFrame() if use_ledger else budget_edits.adjustment_rows()
    present = [frame for frame in (imported, adjusted) if not frame.empty]
    extras = pd.concat(present, ignore_index=True) if present else pd.DataFrame()
    if use_ledger and ledger_csv:
        pivot = _ledger_pivot(ledger_csv, spec)
        st.caption(f"YTD average and trailing {window}-month running average vs monthly "
                   "goal. Actuals from the external categorized ledger — only the date "
                   "and person filters apply here.")
    else:
        shown = _reaching_legacy(spec, imported)
        pivot = _add_legacy(_model_pivot(cube, shown), extras, shown)
        st.caption(f"YTD average and trailing {window}-month running average vs monthly goal.")
        if not imported.empty:
            st.caption(f"Spending through {imported['date'].max()} comes from the imported sheet "
                       "history, to which only the date and person filters apply.")
        if not adjusted.empty:
            st.caption(f"{len(adjusted)} manual adjustment{'s are' if len(adjusted) != 1 else ' is'} "
                       "included, to which only the date and person filters apply.")
        spec = shown

    if net_offsets:
        if use_ledger:
            pivot = add_pivots(pivot, offset_source_pivot(cube, spec, [o.source for o in budget.offsets]))
        pivot, missing_offsets = apply_offsets(pivot, budget.offsets)
        for source in [] if use_ledger else missing_offsets:
            st.info(f"No “{source}” rows in this period, so it is not netted against "
                    "the categories it offsets.")
    else:
        pivot = without_sources(pivot, budget.offsets)
    pivot, projects = split_projects(pivot, budget.projects)

    if averaging == COMPLETE_MONTHS:
        months = averaging_months(*spec.bounds(), list(pivot.columns))
        st.caption(f"Averages are over the {len(months)} complete months in the period; a "
                   "month the period only clips is left out.")
    else:
        months = sorted(pivot.columns)
        st.caption(f"Averages are over the {len(months)} months that have spending, "
                   "partial months included.")
    averaged = pivot.reindex(columns=months, fill_value=0.0) if not pivot.empty else pivot
    avg = _running_avg(averaged, window)
    ytd = _ytd_avg(averaged)
    year = int(spec.bounds()[1][:4])
    avg_col = f"{window}mo Avg"
    year_col = f"{max([m[:4] for m in averaged.columns], default=year)} avg"
    cats = sorted(set(avg.index) | set(budget.goal_categories()))

    rows = []
    for cat in cats:
        a = float(avg.get(cat, 0.0))
        y = float(ytd.get(cat, 0.0))
        g = budget.goal(cat, year)
        rows.append({
            "Category": cat,
            year_col: y,
            avg_col: a,
            "Goal": g if g is not None else float("nan"),
            "% of Goal": (a / g * 100.0) if g else float("nan"),
            "Budget Diff": (a - g) if g is not None else float("nan"),
            "_hidden": state.is_hidden("tier1", cat),
        })
    table = pd.DataFrame(rows)
    table = table[(table[avg_col] > 0) | (table[year_col] > 0)
                  | table["Goal"].notna()].reset_index(drop=True)

    indexed = table.drop(columns="_hidden").set_index("Category")
    grey_rows = pd.Series(table["_hidden"].values, index=indexed.index)
    styler = style_table(
        indexed,
        money_cols=[year_col, avg_col, "Goal", "Budget Diff"],
        pct_cols=["% of Goal"],
        diverging={"% of Goal": 100.0, "Budget Diff": 0.0},
        grey_rows=grey_rows,
    )

    vis = table[~table["_hidden"]]
    tot_a = float(vis[avg_col].sum())
    tot_g = float(vis["Goal"].dropna().sum())
    mort_a, mort_g = _cat(vis, "Mortgage", avg_col)
    house_a, house_g = _cat(vis, "House", avg_col)
    derived = pd.DataFrame(
        [
            ("Total (monthly)", tot_a, tot_g),
            ("Annualized", tot_a * 12, tot_g * 12),
            ("Less Mortgage", (tot_a - mort_a) * 12, (tot_g - mort_g) * 12),
            ("Less Mortgage & Home", (tot_a - mort_a - house_a) * 12,
             (tot_g - mort_g - house_g) * 12),
        ],
        columns=["", "Actual", "Goal"],
    )

    # Side by side on wide screens; the CSS media query stacks them when narrow.
    # Each table fills its column and is drag-resizable (global CSS).
    left, right = st.columns([3, 2])
    with left:
        picked = page_nav.picked_row(st.dataframe(
            styler, width="stretch", height=table_height(len(indexed)),
            on_select="rerun", selection_mode="single-row", key="budget_pick"))
        st.caption("Select a row for its transactions.")
        if picked is not None:
            page_nav.open_spending(budget_cat=indexed.index[picked])
    with right:
        st.dataframe(style_table(derived.set_index(""), money_cols=["Actual", "Goal"]),
                     width="stretch")
        st.caption("Budget categories only; projects and offsets as configured.")
        if table["_hidden"].any():
            hidden_names = table.loc[table["_hidden"], "Category"].tolist()
            st.caption(f"Hidden from totals: {md_text(', '.join(hidden_names))}")

    if not projects.empty:
        st.subheader("Projects")
        st.caption("Tracked against their earmark and left out of the monthly totals above.")
        st.dataframe(style_table(projects.set_index("Project"), money_cols=["Spent", "Earmark", "Left"],
                                 pct_cols=["% used"]), width="stretch")
    with st.expander("Monthly grid"):
        grid = monthly_grid(pivot, months)
        if grid.empty:
            st.caption("No spend in this period.")
        else:
            picked = page_nav.picked_row(st.dataframe(
                style_table(grid, money_cols=list(grid.columns)), width="stretch",
                height=table_height(len(grid)), on_select="rerun", selection_mode="single-row",
                key="grid_pick"))
            if picked is not None and grid.index[picked] != "Total":
                first, last = grid_months(pivot)
                page_nav.open_spending(budget_cat=grid.index[picked], period=(first, last),
                                       period_label=month_span([first[:7], last[:7]]))
    if not use_ledger:
        _adjustments_panel(cube, spec, known_categories(budget, pivot.index))
    _history(cube, spec, budget, extras, net_offsets)
    if ledger_present and ledger_csv:
        _compare_sources(cube, original_spec, ledger_csv, window, budget.offsets)
    _trends(pivot, window)
    _export_buttons(indexed, pivot)


def _compare_sources(cube: Cube, spec: GroupingSpec, ledger_csv: str, window: int,
                     offsets: list[Offset]) -> None:
    # The source rows are the archive's in both, so they are never a disagreement.
    model = without_sources(_model_pivot(cube, spec), offsets)
    ledger = without_sources(_ledger_pivot(ledger_csv, spec), offsets)
    months = averaging_months(*spec.bounds(), sorted(set(model.columns) | set(ledger.columns)))
    with st.expander("Compare the budget model with the converter ledger"):
        diff = compare_averages(model, ledger, months, window)
        if diff.empty:
            st.caption("The two sources agree to the dollar in every category.")
            return
        st.caption(f"Trailing {window}-month average per category where they differ. "
                   "The ledger honors only the date and person filters, so clear the other "
                   "filters before reading a difference as a disagreement.")
        st.dataframe(style_table(diff.set_index("Category"),
                                 money_cols=[MODEL_SOURCE, LEDGER_SOURCE, "Difference"]),
                     width="stretch")


def _export_buttons(summary: pd.DataFrame, pivot: pd.DataFrame) -> None:
    """Paste-ready CSV downloads for the Google-Sheet copy/paste flow.

    Emits RAW numbers (not the on-screen ``$``/``%`` strings) so the target Sheet
    can re-sum them, and formula-escapes every cell (security baseline). Two shapes:
    the summary table as shown, and the full category × month grid.
    """
    c1, c2 = st.columns(2)
    c1.download_button(
        "Summary CSV",
        sanitize_for_csv(summary.reset_index()).to_csv(index=False),
        file_name="budget_vs_actual.csv", mime="text/csv", width="stretch",
    )
    if not pivot.empty:
        grid = pivot.round(2).reset_index().rename(columns={"budget_cat": "Category",
                                                            "category": "Category"})
        c2.download_button(
            "Monthly grid CSV",
            sanitize_for_csv(grid).to_csv(index=False),
            file_name="budget_monthly_grid.csv", mime="text/csv",
            width="stretch",
        )


def _trends(pivot: pd.DataFrame, window: int) -> None:
    """Monthly spend stacked by category, with a running-average overlay.

    Driven by the same category × month pivot as the table (so both views agree
    on the source), minus hidden categories."""
    st.subheader("Trends")
    if pivot.empty:
        st.caption("No spend to chart.")
        return
    visible = [c for c in pivot.index if not state.is_hidden("tier1", c)]
    piv = pivot.loc[visible].T.sort_index()         # rows = month, cols = category
    if piv.empty:
        st.caption("No spend to chart.")
        return
    series = _fold_tail(piv, _TREND_SERIES)
    colors = theme.series_colors([c for c in series.columns if c != TAIL_SERIES])
    labels = pd.to_datetime(series.index).strftime("%b %Y")
    fig = go.Figure()
    # go.Bar rather than px.bar: px gives every trace its own offsetgroup, and plotly.js
    # then draws the "stacked" bars side by side.
    for cat in series.columns:
        fig.add_bar(x=labels, y=series[cat], name=cat,
                    marker=dict(color=colors.get(cat, theme.OTHER),
                                line=dict(color=theme.PAPER_1, width=1)),
                    hovertemplate="%{y:$,.0f}<extra>" + cat + "</extra>")
    roll = piv.sum(axis=1).rolling(min(window, len(piv)), min_periods=1).mean()
    fig.add_scatter(x=labels, y=roll.values, mode="lines+markers",
                    name=f"{window}-month average", line=dict(color=theme.NET, width=2),
                    hovertemplate="%{y:$,.0f}<extra>" + f"{window}-month average</extra>")
    fig.update_layout(barmode="relative", height=430, margin=dict(t=10), hovermode="x unified",
                      xaxis=dict(title=None, type="category"),
                      yaxis=dict(title=None, tickprefix="$", tickformat=",.0f"))
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})


TAIL_SERIES = "Smaller categories"
# One series per categorical palette slot (theme.CATEGORICAL holds seven).
_TREND_SERIES = 7


def _fold_tail(piv: pd.DataFrame, keep: int) -> pd.DataFrame:
    """The `keep - 1` largest categories by total, plus one column summing the rest: past
    the palette every series would share the neutral and be told apart by nothing."""
    order = list(piv.sum().sort_values(ascending=False).index)
    if len(order) <= keep:
        return piv[order]
    head, tail = order[:keep - 1], order[keep - 1:]
    return piv[head].assign(**{TAIL_SERIES: piv[tail].sum(axis=1)})


def _cat(table: pd.DataFrame, name: str, avg_col: str) -> tuple[float, float]:
    row = table[table["Category"] == name]
    if row.empty:
        return 0.0, 0.0
    return float(row[avg_col].iloc[0]), float(row["Goal"].fillna(0).iloc[0])
