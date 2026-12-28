"""Checks: whether the archive is whole and every way of adding it up agrees."""
from __future__ import annotations

import streamlit as st

import ui
from cube import CATEGORY_LEVELS, Cube, GroupingSpec
from ui.bar import Bar
from viz import money_cents, plural, usd

_NAMES = {"tier0": "necessity", "tier1": "category", "tier2": "subcategory", "atom": "bank code", "account_type": "account type"}


def tie_out(cube: Cube, spec: GroupingSpec) -> list[dict]:
    """Each grouping's sum against the grand total: a row counted twice, or under no value,
    shows as a difference."""
    filters = {**spec.filters, "flow": "spend"}
    grand = cube.total(GroupingSpec(filters=filters, date_from=spec.date_from, date_to=spec.date_to))["spend"]
    out = []
    for column in [*CATEGORY_LEVELS, "person", "channel", "account_type"]:
        g = cube.rollup(GroupingSpec(group_by=[column], filters=filters, date_from=spec.date_from, date_to=spec.date_to, measures=["spend"], order_by=None))
        total = float(g["spend"].sum()) if not g.empty else 0.0
        out.append({"id": f"sum_{column}", "name": f"Sum by {_NAMES.get(column, column)}", "value": money_cents(total), "ok": abs(total - grand) < 0.01})
    return out


def health(qc: dict, conflicts: int, left_alone: int) -> list[dict]:
    unmapped = qc.get("unmapped_atoms", [])
    unread = qc.get("n_unreadable_lines") or 0
    return [{"id": "mapped", "name": "Every category mapped", "value": f"{len(unmapped):,} missing", "ok": not unmapped},
            {"id": "readable", "name": "Every line of the archive read", "value": f"{unread:,} unreadable", "ok": not unread},
            {"id": "other", "name": "Spend in Other", "value": f"{qc.get('pct_spend_other', 0.0):.1f}%", "ok": True},
            {"id": "conflicts", "name": "Conflicts to settle", "value": f"{conflicts:,}", "ok": not conflicts},
            {"id": "left", "name": "Sheet edits not carried over", "value": f"{left_alone:,}", "ok": not left_alone}]


def checks_table(key: str, checks: list[dict], **more) -> dict | None:
    return ui.table(key, [ui.col("ok", "", 34, kind="mark", sort=False), ui.col("name", "Check", None, min=150), ui.col("value", "", 120, "r", sort=False)],
                    [{"id": c["id"], "name": c["name"], "c": {"ok": {"ok": c["ok"]}, "name": c["name"], "value": ui.cell(c["value"], tone="muted" if c["ok"] else "bad")}} for c in checks],
                    label="Checks", rh=30, **more)


def verdict(checks: list[dict]) -> str:
    failed = sum(not c["ok"] for c in checks)
    return f"{failed} of {len(checks)} need a look" if failed else "all pass"


def sheet_state() -> tuple[int, int]:
    """Conflicts to settle and edits not carried over; a file that cannot be read is one of each."""
    import sheet_conflicts
    from views import data_issues_view
    try:
        return len(sheet_conflicts.unsettled(data_issues_view.ROOT)), len(sheet_conflicts.problems(data_issues_view.ROOT))
    except sheet_conflicts.DamagedFile:
        return 1, 1


def render(cube: Cube, qc: dict, bar: Bar) -> None:
    bar.title("Checks")
    bar.period()
    bar.person()
    bar.facets()
    with st.container(key="content"):
        ui.figures("qc_figures", [
            ui.figure("Transactions", f"{qc.get('n_transactions', 0):,}", "whole archive"), ui.figure("Spending", usd(qc.get("spend_total", 0.0))), ui.figure("Income", usd(qc.get("income_total", 0.0))),
            ui.figure("Net", usd(qc.get("net_total", 0.0))), ui.figure("Left out", f"{qc.get('n_excluded', 0):,}", usd(qc.get("excluded_sum", 0.0)), tip="Transfers and card payments: money moved, not spent."),
            ui.figure("Settled pending dropped", f"{qc.get('n_settled_pending_dropped', 0):,}", tip="Pending charges replaced by the posted one.")], label="Whole archive")
        sums, state = tie_out(cube, bar.spec()), health(qc, *sheet_state())
        left, right = st.columns(2)
        with left, ui.panel("qc_sums", "Totals add up", f"in the period and filters above, {verdict(sums)}"):
            checks_table("qc_sum_rows", sums)
        with right, ui.panel("qc_health", "Archive", f"whole archive, {verdict(state)}"):
            checks_table("qc_health_rows", state)
        if qc.get("n_unreadable_lines"):
            ui.attention("Part of the archive cannot be read", f"{plural(qc['n_unreadable_lines'], 'line')} left out, so every figure is missing those transactions.", tone="bad")
        if unmapped := qc.get("unmapped_atoms", []):
            with ui.panel("qc_unmapped", "Categories missing from taxonomy.yaml", f"{plural(len(unmapped), 'code')}, {plural(qc.get('n_unmapped_rows', 0), 'charge')}"):
                ui.table("qc_unmapped_rows", [ui.col("code", "Bank code", None)], [{"id": str(a), "c": {"code": str(a)}} for a in unmapped], label="Codes not mapped", maxh=300)
