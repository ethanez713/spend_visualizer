"""Period-over-period comparisons, spending pace and what is still to come this month."""
from __future__ import annotations

from calendar import monthrange
from datetime import date

import pandas as pd

from periods import add_months, month_start


def _month_key(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def cumulative_by_day(rows: pd.DataFrame, month: date, through_day: int | None = None) -> pd.Series:
    """Running spend total indexed by day of month (1..last day, or ..through_day).

    Days without spend carry the running total forward, so two months can be read
    against each other at any day.
    """
    last = through_day or monthrange(month.year, month.month)[1]
    in_month = rows[rows["month"] == _month_key(month)]
    daily = in_month.groupby(in_month["date_resolved"].str[8:10].astype(int))["spend"].sum()
    return daily.reindex(range(1, last + 1), fill_value=0.0).cumsum()


def average_month_pace(rows: pd.DataFrame, anchor: date, months: int, through_day: int = 28) -> pd.Series | None:
    """Mean cumulative curve of the `months` whole months before the anchor's month.

    Up to day 28 no month has ended. Past it a shorter month keeps its total, so day 31 is
    the average of the whole months. None when the archive holds none of those months.
    """
    present = set(rows["month"].dropna())
    curves = []
    for i in range(1, months + 1):
        m = add_months(month_start(anchor), -i)
        if _month_key(m) in present:
            curves.append(cumulative_by_day(rows, m, through_day=through_day))
    if not curves:
        return None
    return pd.concat(curves, axis=1).mean(axis=1)


def period_changes(rows: pd.DataFrame, col: str, current: tuple[date, date],
                   previous: tuple[date, date]) -> pd.DataFrame:
    """Spend per `col` value in two periods: columns Current, Previous, Change.

    Sorted by the size of the change, largest first, whichever its direction.
    """
    def total(span: tuple[date, date]) -> pd.Series:
        d = rows["date_resolved"].str[:10]
        sel = rows[(d >= span[0].isoformat()) & (d <= span[1].isoformat())]
        return sel.groupby(col)["spend"].sum()

    out = pd.DataFrame({"Current": total(current), "Previous": total(previous)}).fillna(0.0)
    out["Change"] = out["Current"] - out["Previous"]
    out = out[(out["Current"] > 0) | (out["Previous"] > 0)]
    return out.reindex(out["Change"].abs().sort_values(ascending=False).index)


def month_at_pace(spent: float, once: float, day: int, days: int) -> float:
    """Where a month ends if it goes on as it began. ``once`` is the part of ``spent`` that
    comes one time a month, such as the rent, and is not scaled up."""
    return (spent - once) / day * days + once


def pace_from(value: float, end: float, day: int, days: int) -> list[float]:
    """A straight run from today's total to the month's projected end, one value a day."""
    left = days - day
    return [value + (end - value) * i / left for i in range(left + 1)] if left else [value]
