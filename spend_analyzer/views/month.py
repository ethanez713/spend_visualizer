"""Month: how one month is going, against its budget and the months before it."""
from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta

import pandas as pd
import streamlit as st

import insights
import page_nav
import recurring
import settings
import ui
from config_io import Budget
from cube import Cube, GroupingSpec
from periods import add_months, complete_months, month_start
from ui.bar import Bar, span
from viz import category_name, num, pct, plural, short_day, signed, usd
from views._charges import charges
from views.spending import NO_LINE

AVERAGE_MONTHS = 12
SPARK_MONTHS = 10
BILLS_AHEAD_DAYS = 30
# Paid one time a month, so the pace does not multiply them.
PAID_ONCE = ["Rent", "Mortgage"]


def key_of(month: date) -> str:
    return f"{month:%Y-%m}"


def render(cube: Cube, bar: Bar, budget: Budget, n_review: int, to_review: pd.DataFrame) -> None:
    month = bar.month_stepper()
    bar.person()
    bar.facets()
    bar.find("find_from_month", submit=lambda text: page_nav.open_spending(search=text))
    bar.gap()
    present = set(cube.df["month"].dropna())
    compare = bar.one("Compare", "month_compare", _comparisons(month, present), settings.get("compare"))
    with st.container(key="content"):
        rows = cube.filtered(GroupingSpec(filters=bar.filters))
        if rows.empty:
            ui.attention("No charges", "Nothing matches these filters.")
            return
        _body(cube, bar, budget, rows, month, compare, present, n_review, to_review)


def _comparisons(month: date, present: set[str]) -> dict[str | None, str]:
    options: dict[str | None, str] = {}
    last, year_ago = add_months(month, -1), add_months(month, -12)
    if key_of(last) in present:
        options[settings.LAST_MONTH] = f"{last:%B}"
        options[settings.AVERAGE_MONTH] = "Average month"
    if key_of(year_ago) in present:
        options[settings.LAST_YEAR] = f"{year_ago:%B %Y}"
    return options or {None: "Nothing earlier"}


def _through(rows: pd.DataFrame, month: date, day_no: int) -> pd.DataFrame:
    """A month's rows up to a day of it; a shorter month is taken whole."""
    in_month = rows[rows["month"] == key_of(month)]
    return in_month[in_month["date_resolved"].str[8:10].astype(int) <= day_no]


def _whole_months_before(rows: pd.DataFrame, month: date) -> list[date]:
    whole = complete_months(date.fromisoformat(rows["date_resolved"].min()[:10]), month - timedelta(days=1))
    return [date.fromisoformat(f"{m}-01") for m in whole[-AVERAGE_MONTHS:]]


def _against(rows: pd.DataFrame, month: date, compare: str | None, day_no: int, column: str, value: str = "spend") -> pd.Series:
    """What the comparison had reached on the same day, for each value of ``column``."""
    if compare is None:
        return pd.Series(dtype=float)
    if compare == settings.AVERAGE_MONTH:
        held = _whole_months_before(rows, month)
        if not held:
            return pd.Series(dtype=float)
        return pd.concat([_through(rows, m, day_no) for m in held]).groupby(column)[value].sum() / len(held)
    other = add_months(month, -1 if compare == settings.LAST_MONTH else -12)
    return _through(rows, other, day_no).groupby(column)[value].sum()


def _body(cube, bar, budget, rows, month, compare, present, n_review, to_review) -> None:
    rows = rows.assign(line=rows["budget_cat"].where(rows["budget_cat"].notna(), NO_LINE), everything="all")
    day_no, days = bar.anchor.day, monthrange(month.year, month.month)[1]
    open_month = day_no < days
    goals = {c: g for c in budget.goal_categories() if (g := budget.goal(c, month.year)) is not None}
    this = _through(rows, month, day_no)
    spent, income = float(this["spend"].sum()), float(this["income"].sum())
    reference = compare_name(month, compare)
    sched = _bills(cube, bar)
    pace = _figures(rows, this, spent, income, goals, month, compare, reference, day_no, days if open_month else 0,
                    sched, n_review, to_review)

    left, right = st.columns([538, 680])
    with left, ui.panel("curve", "Spending by day", _curve_note(compare, reference, _whole_months_before(rows, month)), stretch=True):
        _curve(rows, month, compare, present, day_no, days, open_month, sum(goals.values()), pace)
    with right, ui.panel("categories", "Categories", usd(spent), stretch=True):
        _categories(cube, bar, rows, this, goals, month, compare, reference, day_no, days, open_month)
    left, right = st.columns([818, 402])
    with left:
        _largest(bar, rows)
    with right:
        _bills_panel(bar, sched, open_month or month == month_start(bar.archive_end), rows, month)


def compare_name(month: date, compare: str | None) -> str:
    return {settings.LAST_MONTH: f"{add_months(month, -1):%B}", settings.AVERAGE_MONTH: "average",
            settings.LAST_YEAR: f"{add_months(month, -12):%b %Y}"}.get(compare or "", "")


def _curve_note(compare, reference, whole_before) -> str:
    drawn = [] if compare in (None, settings.AVERAGE_MONTH) else [reference]
    return ", ".join([*drawn, "average month"] if whole_before else drawn)


def _figures(rows, this, spent, income, goals, month, compare, reference, day_no, days, sched, n_review, to_review):
    before = _against(rows, month, compare, day_no, "everything")
    before_in = _against(rows, month, compare, day_no, "everything", "income")
    goal, net = sum(goals.values()), income - spent
    change = spent - float(before.sum()) if len(before) else None
    once = float(this.loc[this["line"].isin(PAID_ONCE), "spend"].sum())
    pace = insights.month_at_pace(spent, once, day_no, days) if days else None

    def since(change: float) -> str:
        return f"{signed(change, '$')} on {reference}" if abs(change) >= .5 else f"same as {reference}"

    items = [
        ui.figure("Spent", usd(spent), since(change) if change is not None else "",
                  "" if not change else "bad" if change > 0 else "good"),
        ui.figure("Budget", usd(goal), f"{pct(spent / goal * 100)} used") if goal else None,
        ui.figure("At this pace", usd(pace), *_over_under(pace, goal),
                  tip=f"Spent over {day_no} days, carried on to day {days}. Rent or a mortgage counts once.") if pace is not None else None,
        ui.figure("Income", usd(income), since(income - float(before_in.sum())) if len(before_in) else ""),
        ui.figure("Net", usd(net), f"{pct(net / income * 100)} saved" if income > 0 else ""),
    ]
    if days:
        due = _due(sched)
        items.append(ui.figure("Still to come", usd(due["Typical charge"].sum()), plural(len(due), "bill"),
                               tip=f"Repeating bills due in the {BILLS_AHEAD_DAYS} days after the newest charge."))
    shops = to_review["merchant"].fillna(to_review["name"]).nunique() if n_review else 0
    items.append(ui.figure("To review", f"{n_review:,}", f"from {plural(shops, 'shop')}" if n_review else "all signed off",
                           "accent" if n_review else "good", act="Review"))
    if ui.figures("month_figures", items, label=f"{month:%B %Y}"):
        page_nav.open_page("Review")
    return pace


def _over_under(pace: float, goal: float) -> tuple[str, str]:
    if not goal:
        return "", ""
    left = goal - pace
    return f"{usd(abs(left))} {'under' if left >= 0 else 'over'}", "good" if left >= 0 else "bad"


def _curve(rows, month, compare, present, day_no, days, open_month, goal, pace) -> None:
    def values(m: date, through: int | None = None) -> list[float]:
        return [round(float(v), 2) for v in insights.cumulative_by_day(rows, m, through)]

    lines = []
    whole = _whole_months_before(rows, month)
    average = insights.average_month_pace(rows, month, len(whole), through_day=31) if whole else None
    if average is not None:
        steps = [round(float(v), 2) for v in average]
        lines.append({"kind": "avg", "name": f"Average of {plural(len(whole), 'month')}", "label": f"average month {num(steps[-1])}",
                      "from": 1, "values": [*steps[:days - 1], steps[-1]]})
    other = add_months(month, -12 if compare == settings.LAST_YEAR else -1)
    if compare is not None and key_of(other) in present:
        ref = values(other)
        lines.append({"kind": "ref", "name": f"{other:%B %Y}", "label": f"{other:%b} {num(ref[-1])}", "from": 1, "values": ref[:days]})
    now = values(month, day_no)
    if pace is not None:
        lines.append({"kind": "pace", "name": "At this pace", "label": f"at this pace {num(pace)}", "from": day_no,
                      "values": [round(v, 2) for v in insights.pace_from(now[-1], pace, day_no, days)]})
    lines.append({"kind": "now", "name": f"{month:%B %Y}", "label": f"{month:%b} {num(now[-1])}", "from": 1, "values": now})
    ui.chart("month_curve", "curve", height=346, days=days, day=day_no if open_month else None, lines=lines, budget=goal or None,
             budget_label=f"budget {num(goal)}", label=f"Running total of {month:%B %Y}, {num(now[-1])} on day {day_no}")


def _categories(cube, bar, rows, this, goals, month, compare, reference, day_no, days, open_month) -> None:
    now = this.groupby("line")["spend"].sum()
    before = _against(rows, month, compare, day_no, "line")
    names = [n for n in dict.fromkeys([*goals, *now.index, *before.index])
             if goals.get(n) or abs(now.get(n, 0)) >= .005 or abs(before.get(n, 0)) >= .005]
    names.sort(key=lambda n: -float(now.get(n, 0)))
    months = _spark_months(rows, month)
    by_month = rows[rows["month"].isin(months)].pivot_table(index="line", columns="month", values="spend", aggfunc="sum").reindex(columns=months).fillna(0.0)
    widest = max([abs(float(now.get(n, 0)) - float(before.get(n, 0))) for n in names if n not in PAID_ONCE] or [0]) or 1
    today = day_no / days * 100 if open_month else None

    def cells(name: str | None) -> dict:
        def of(series) -> float:
            return float(series.sum()) if name is None else float(series.get(name, 0))
        value, was, goal = of(now), of(before), sum(goals.values()) if name is None else goals.get(name)
        change, share = value - was, value / goal * 100 if goal else None
        ahead = share is not None and share > 100 or (today is not None and share is not None and share > today and name not in PAID_ONCE and name is not None)
        history = by_month.sum() if name is None else by_month.loc[name] if name in by_month.index else pd.Series(0.0, index=months)
        tone = "" if abs(change) < .5 else "bad" if change > 0 else "good"
        return {
            "name": ui.cell("Total" if name is None else category_name(name), go=name is not None),
            "now": ui.cell(num(value), bold=True, s=value), "was": ui.cell(num(was), tone="" if name is None else "muted", s=was),
            "bar": {"f": max(-1, min(1, change / widest)) if name is not None else 0, "t": tone, "s": change},
            "change": ui.cell(signed(change), tone=tone or "muted", s=change),
            "goal": {"p": share or 0, "day": today, "t": "bad" if ahead and share and share > 0 else "", "s": share or 0,
                     "tip": f"{usd(value)} of {usd(goal)}"} if goal else None,
            "share": ui.cell(pct(share), tone="bad" if ahead else "", bold=name is None, s=share or 0) if goal else ui.cell("none", tone="muted", s=-1),
            "spark": {"l": [round(max(0.0, float(v)), 2) for v in history], "open": True, "s": float(history.sum())},
        }

    first = date(month.year, month.month, 1)
    was_title = "" if not reference else f"{reference[:3] if compare == settings.LAST_MONTH else reference.capitalize()}" + (f" 1\u2013{day_no}" if open_month else "")
    columns = [ui.col("name", "Category", None, min=118), ui.col("now", f"{month:%B}" if len(f"{month:%B}") <= 6 else f"{month:%b}", 62, "r")]
    if reference:
        columns += [ui.col("was", was_title, 78, "r"), ui.col("bar", "", 88, kind="delta", sort=False), ui.col("change", "Change", 58, "r")]
    if goals:
        columns += [ui.col("goal", f"line = day {day_no}" if open_month else "Of its goal", 124, kind="bullet", tip="How much of the goal is spent. The line is today."),
                    ui.col("share", "Used", 52, "r")]
    columns.append(ui.col("spark", f"{len(months)} months" if len(months) > 1 else "1 month", 80, kind="spark"))
    event = ui.table("month_categories", columns, [{"id": n, "name": category_name(n), "c": cells(n)} for n in names],
                     total=cells(None), pick=True, label="Categories", rh=29, maxh=346, empty="Nothing spent yet")
    if event and event["type"] == "pick":
        period = (first.isoformat(), bar.anchor.isoformat())
        name = event["id"]
        page_nav.open_spending(budget_cat=name, period=period, period_label=span(first, bar.anchor, bar.archive_end))


def _spark_months(rows: pd.DataFrame, month: date) -> list[str]:
    first = rows["month"].dropna().min()
    return [k for k in (key_of(add_months(month, -i)) for i in range(SPARK_MONTHS - 1, -1, -1)) if k >= first]


def _largest(bar: Bar, rows: pd.DataFrame) -> None:
    since = date.fromisoformat(bar.spec().bounds()[0])
    options = {"month": f"{bar.month:%B}", "period": f"Since {since:%B}" if since.year == bar.month.year or bar.month.month < since.month else f"Since {since:%b %Y}"}
    reach = st.session_state.get("month_largest") or "period"
    first = bar.month if reach == "month" else since
    days = rows["date_resolved"].str[:10]
    spent = rows[(rows["flow"] == "spend") & (days >= first.isoformat()) & (days <= bar.anchor.isoformat())]
    # Repeating bills would fill the list with the same row every month.
    top = spent[~spent["refund"] & (spent["recurrence"] != "recurring")].nlargest(10, "abs_amount")
    with ui.panel("largest", "Largest, repeating bills left out", f"{len(top)} of {len(spent):,}, {usd(top['spend'].sum())}", stretch=True) as panel:
        panel.tools.segmented_control("Reach", list(options), format_func=options.get, default="period", required=True,
                                      key="month_largest", label_visibility="collapsed", persist_state="session")
        event = charges(top, "month_top", ["date", "amount", "merchant", "category", "sub", "person", "account", "fix"],
                        newest=bar.archive_end, order=("amount", True), pick=True, empty="No purchases")
        if event and event["type"] == "pick":
            page_nav.open_spending(search=str(top.loc[top["transaction_id"] == event["id"], "merchant"].iloc[0]))


def _bills(cube: Cube, bar: Bar) -> pd.DataFrame:
    """The repeating bills, read from the latest year whatever month is open."""
    rows = cube.filtered(GroupingSpec(filters={**bar.filters, "flow": "spend"},
                                      date_from=str(add_months(bar.archive_end, -12))))
    return recurring.schedule(rows[rows["recurrence"] == "recurring"], bar.archive_end).assign(
        until=(bar.archive_end + timedelta(days=BILLS_AHEAD_DAYS)).isoformat())


def _due(sched: pd.DataFrame) -> pd.DataFrame:
    return sched[sched["Next expected"].notna() & ~sched["Overdue"] & (sched["Next expected"].fillna("") <= sched["until"])]


def _bills_panel(bar: Bar, sched: pd.DataFrame, current: bool, rows: pd.DataFrame, month: date) -> None:
    if current:
        due = _due(sched).sort_values("Next expected")
        title, about = "Bills still to come", f"{usd(due['Typical charge'].sum())} in {BILLS_AHEAD_DAYS} days"
        listed = [(r["merchant_id"], r["Merchant"], r["Cadence"], r["Typical charge"], r["Next expected"]) for _, r in due.iterrows()]
        when, empty = "Due", "No bill expected"
    else:
        paid = rows[(rows["month"] == key_of(month)) & (rows["recurrence"] == "recurring") & (rows["flow"] == "spend")]
        cadence = dict(zip(sched["merchant_id"], sched["Cadence"]))
        title, about = "Bills paid", usd(paid["spend"].sum())
        listed = [(r["transaction_id"], r["merchant"], cadence.get(r["merchant_id"], ""), r["spend"], r["date_resolved"])
                  for _, r in paid.sort_values("date_resolved").iterrows()]
        when, empty = "Paid", "No repeating bill"
    with ui.panel("bills", title, about, stretch=True):
        names = {str(i): name for i, name, *_ in listed}
        event = ui.table("month_bills", [ui.col("name", "Merchant", None, min=120), ui.col("every", "Every", 104),
                                         ui.col("about", "About" if current else "Amount", 62, "r"), ui.col("due", when, 62, "r")],
                         [{"id": str(i), "name": name, "c": {"name": name, "every": every, "about": ui.cell(num(amount), s=float(amount)),
                                                             "due": ui.cell(short_day(on, bar.archive_end), s=on)}}
                          for i, name, every, amount, on in listed], pick=True, label=title, rh=26, maxh=300, empty=empty)
        if event and event["type"] == "pick":
            page_nav.open_merchant(names[event["id"]])

