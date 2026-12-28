"""Cash flow: income against spending over time, and where the income went."""
from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
import streamlit as st

import page_nav
import theme
import ui
from cube import Cube, GroupingSpec
from periods import add_months, covered_from, month_end, previous_period
from ui.bar import Bar, day
from viz import category_name, num, pct, plural, sanitize_for_csv, signed, usd

_TIMEFRAMES = {"Month": ["month"], "Quarter": ["year", "quarter"], "Year": ["year"]}
_VIEWS = ["Over time", "Where it went"]
_SANKEY_CATEGORIES = 8


def render(cube: Cube, bar: Bar) -> None:
    bar.period()
    bar.person()
    bar.facets()
    bar.find("find_from_cash", submit=lambda text: page_nav.open_spending(search=text))
    spec = bar.spec()
    base: dict[str, Any] = {"filters": spec.filters, "date_from": spec.date_from, "date_to": spec.date_to}
    view = st.session_state.get("cash_view") or _VIEWS[0]
    timeframe = st.session_state.get("cash_timeframe") or "Month"
    with st.container(key="content"):
        periods = cube.rollup(GroupingSpec(group_by=_TIMEFRAMES[timeframe], measures=["spend", "income"], order_by=None, **base))
        if periods.empty:
            ui.attention("No income or spending", "Nothing matches these filters.")
            return
        periods = _label_periods(periods, timeframe)
        date_from, date_to = (date.fromisoformat(d) for d in spec.bounds())
        first, last = max(bar.earliest, date_from), min(bar.archive_end, date_to)
        periods["partial"] = partial_periods(periods, timeframe, first, last)
        _figures(cube, spec, periods, timeframe, bar.earliest)
        _chart(cube, base, periods, view, timeframe, first, last)
        _table(periods, timeframe, first, last)


def _figures(cube: Cube, spec: GroupingSpec, periods: pd.DataFrame, timeframe: str, earliest: date) -> None:
    income, spend = float(periods["income"].sum()), float(periods["spend"].sum())
    net = income - spend
    prev_from, prev_to = previous_period(*(date.fromisoformat(d) for d in spec.bounds()))
    before = (cube.total(GroupingSpec(filters=spec.filters, date_from=str(prev_from), date_to=str(prev_to)))
              if covered_from(prev_from, earliest) else None)

    def since(now: float, name: str) -> dict:
        if before is None:
            return {}
        change = now - before[name]
        return {"note": f"{signed(change, '$')} on before", "tone": "" if abs(change) < .5 else "good" if (change > 0) != (name == "spend") else "bad",
                "tip": f"Against {day(prev_from, year=True)} to {day(prev_to, year=True)}."}

    whole = periods[~periods["partial"]]
    items = [ui.figure("Income", usd(income), **(since(income, "income") or {"note": plural(len(periods), timeframe.lower())})),
             ui.figure("Spending", usd(spend), **since(spend, "spend")), ui.figure("Net", usd(net), **since(net, "net")),
             ui.figure("Saved", pct(net / income * 100) if income > 0 else "\u2013", "of income")]
    if len(whole) > 1:
        for name, row, tone in (("Best", whole.loc[whole["net"].idxmax()], "good"), ("Weakest", whole.loc[whole["net"].idxmin()], "bad")):
            items.append(ui.figure(f"{name} {timeframe.lower()}", f"{_short(row, timeframe)}, {usd(row['net'])}", pct(row["rate"]) if row["rate"] == row["rate"] else "", tone))
    ui.figures("cash_figures", items)


def _short(row, timeframe: str) -> str:
    return f"{date.fromisoformat(row['month'] + '-01'):%b}" if timeframe == "Month" else str(row["period"])


def _label_periods(periods: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    out = periods.copy()
    if timeframe == "Quarter":
        out["period"] = out["year"].astype(int).astype(str) + " " + out["quarter"]
    elif timeframe == "Year":
        out["period"] = out["year"].astype(int).astype(str)
    else:
        out["period"] = pd.to_datetime(out["month"]).dt.strftime("%b %Y")
        out = out.assign(_order=out["month"])
    out = out.sort_values("_order" if "_order" in out else "period").reset_index(drop=True)
    out["net"] = out["income"] - out["spend"]
    out["rate"] = (out["net"] / out["income"] * 100).where(out["income"] > 0)
    out["cumulative"] = out["net"].cumsum()
    return out


def _period_bounds(row, timeframe: str) -> tuple[date, date]:
    if timeframe == "Month":
        first = date.fromisoformat(f"{row['month']}-01")
        months = 1
    elif timeframe == "Quarter":
        first = date(int(row["year"]), 3 * int(str(row["quarter"]).removeprefix("Q")) - 2, 1)
        months = 3
    else:
        first = date(int(row["year"]), 1, 1)
        months = 12
    return first, month_end(add_months(first, months - 1))


def partial_periods(periods: pd.DataFrame, timeframe: str, earliest: date, anchor: date) -> pd.Series:
    """True where the days from ``earliest`` to ``anchor`` cover a period only in part. Strict, unlike the Budget tab's
    averaging tolerance: the missing days are the ones a paycheck lands on."""
    bounds = [_period_bounds(row, timeframe) for _, row in periods.iterrows()]
    return pd.Series([earliest > first or anchor < last for first, last in bounds],
                     index=periods.index, dtype=bool)


def _coverage_note(first: date, last: date, earliest: date, anchor: date) -> str:
    start = f"from {earliest.day} {earliest:%b}" if earliest > first else ""
    end = f"to {anchor.day} {anchor:%b}" if anchor < last else ""
    return " ".join(part for part in (start, end) if part)


def _chart(cube: Cube, base: dict, p: pd.DataFrame, view: str, timeframe: str, first: date, last: date) -> None:
    over_time = view == _VIEWS[0]
    keys = ui.legend([("box", "good", "Income"), ("box", "accent", "Spending"), ("line", "ink", "Net")]) if over_time else ""
    with ui.panel("cash", "Income and spending" if over_time else "Where it went", keys=keys) as panel:
        panel.tools.segmented_control("View", _VIEWS, default=_VIEWS[0], required=True, key="cash_view", label_visibility="collapsed", persist_state="session")
        panel.tools.segmented_control("Group by", list(_TIMEFRAMES), default="Month", required=True, key="cash_timeframe",
                                      label_visibility="collapsed", persist_state="session")
        with st.container(key="pad_cash"):
            if not over_time:
                _where_it_went(cube, base, float(p["income"].sum()), float(p["spend"].sum()))
                return
            years = timeframe == "Month" and p["month"].str[:4].nunique() > 1
            event = ui.chart("cash_chart", "pairs", height=330, label="Income, spending and net by " + timeframe.lower(),
                             cats=[_tick(row, timeframe, years, first, last) for _, row in p.iterrows()],
                             full=[_named(row, timeframe, first, last) for _, row in p.iterrows()],
                             a=[round(float(v), 2) for v in p["income"]], b=[round(float(v), 2) for v in p["spend"]],
                             net=[round(float(v), 2) for v in p["net"]], partial=p["partial"].tolist())
            if p["partial"].any():
                ui.note("Lighter bars are only partly inside the dates shown, so they do not compare with whole ones.")
            if event and event["type"] == "pick":
                _open_period(p.iloc[int(event["id"])], timeframe, first, last)


def _tick(row, timeframe: str, years: bool, first: date, last: date) -> str:
    if timeframe != "Month":
        return str(row["period"])
    start, end = _period_bounds(row, timeframe)
    if last < end:
        return f"{start:%b} {max(start, first).day}\u2013{last.day}"
    return f"{start:%b %y}" if years and start.month == 1 else f"{start:%b}"


def _named(row, timeframe: str, first: date, last: date) -> str:
    note = _coverage_note(*_period_bounds(row, timeframe), first, last)
    return f"{row['period']}, {note}" if note else str(row["period"])


def _open_period(row, timeframe: str, first: date, last: date) -> None:
    start, end = _period_bounds(row, timeframe)
    page_nav.open_spending(period=(max(start, first).isoformat(), min(end, last).isoformat()), period_label=str(row["period"]))


def _table(p: pd.DataFrame, timeframe: str, first: date, last: date) -> None:
    income = float(p["income"].sum())
    usual = float(p["net"].sum()) / income * 100 if income > 0 else 0.0
    widest = max([abs(r) for r in p["rate"] if r == r] or [0]) or 1

    def cells(row) -> dict:
        rate = float(row["rate"])
        known = rate == rate
        low = known and (rate < 0 or rate < usual / 2)
        return {"name": ui.cell(_named(row, timeframe, first, last), go=True, s=int(row.name)), "income": ui.cell(num(row["income"]), s=float(row["income"])),
                "spend": ui.cell(num(row["spend"]), s=float(row["spend"])), "net": ui.cell(num(row["net"]), bold=True, s=float(row["net"]), tone="bad" if row["net"] < 0 else ""),
                "saved": ui.cell(pct(rate) if known else "\u2013", s=rate if known else -999, tone="bad" if low else ""),
                "bar": {"p": abs(rate) / widest * 100 if known else 0, "t": "bad" if low else "good", "s": rate if known else -999,
                        "tip": f"Less than half of the {pct(usual)} saved over the whole period" if low else ""},
                "running": ui.cell(num(row["cumulative"]), s=float(row["cumulative"]))}

    with ui.panel("cash_table", f"{timeframe}s", plural(len(p), timeframe.lower())) as panel:
        export = p.rename(columns={"period": timeframe, "income": "Income", "spend": "Spending", "net": "Net", "rate": "Saved %", "cumulative": "Running net", "partial": "Partial"})
        export = export[[timeframe, "Income", "Spending", "Net", "Saved %", "Running net", "Partial"]].round(2)
        panel.tools.download_button("CSV", lambda: sanitize_for_csv(export).to_csv(index=False), file_name="cash_flow.csv", mime="text/csv",
                                    key="cash_csv", type="tertiary", on_click="ignore")
        event = ui.table("cash_pick", [ui.col("name", timeframe, 190, stick=True), ui.col("income", "Income", 86, "r"), ui.col("spend", "Spending", 96, "r"), ui.col("net", "Net", 96, "r"),
                                       ui.col("saved", "Saved", 78, "r"), ui.col("bar", "", None, min=140, kind="wide", sort=False), ui.col("running", "Running net", 110, "r")],
                         [{"id": str(i), "name": str(row["period"]), "c": cells(row)} for i, row in p.iterrows()], pick=True, label=f"Cash flow by {timeframe.lower()}", maxh=640)
    if event and event["type"] == "pick":
        _open_period(p.iloc[int(event["id"])], timeframe, first, last)


def _where_it_went(cube: Cube, base: dict, income: float, spend: float) -> None:
    """Income sources into one pool, out to the largest categories and what was kept. A
    shortfall is drawn as a source, so both sides balance."""
    # Income is a single top-level category, so its sources are the subcategories.
    sources = cube.rollup(GroupingSpec(group_by=["tier2"], measures=["income"], order_by="income", **base))
    sources = sources[sources["income"] > 0]
    uses = cube.rollup(GroupingSpec(group_by=["tier1"], measures=["spend"], order_by="spend", **base))
    # More money back than spent: those categories bring money in, so they join the sources.
    refunded = -float(uses.loc[uses["spend"] < 0, "spend"].sum())
    uses = uses[uses["spend"] > 0]
    if sources.empty or uses.empty:
        ui.note("This needs both income and spending in the period.")
        return
    other = theme.series_token(len(theme.SERIES))

    def node(name: str, value: float, token: str) -> dict:
        return {"label": name, "value": round(float(value), 2), "token": token}

    into = [node(category_name(r["tier2"]), r["income"], "good") for _, r in sources.iterrows()]
    if refunded:
        into.append(node("Net refunds", refunded, "good"))
    if spend > income:
        into.append(node("From savings", spend - income, other))
    top, rest = uses.head(_SANKEY_CATEGORIES), uses.iloc[_SANKEY_CATEGORIES:]
    out = [node(category_name(r["tier1"]), r["spend"], theme.series_token(i)) for i, (_, r) in enumerate(top.iterrows())]
    if not rest.empty:
        out.append(node(f"{len(rest)} smaller categories" if len(rest) > 1 else category_name(rest["tier1"].iloc[0]),
                        rest["spend"].sum(), other))
    if income > spend:
        out.append(node("Saved", income - spend, "good"))
    ui.chart("cash_flow", "flow", height=480, sources=into, uses=out, total=round(max(income, spend) + refunded, 2), pool="Income and savings" if spend > income else "Money in",
             label="Income sources on the left, what they paid for on the right")
