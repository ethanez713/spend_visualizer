"""The monthly amounts, wherever they are edited: Budget and Settings show the same form."""
from __future__ import annotations

import streamlit as st

import page_nav
import settings
import ui
from budget_table import known_categories
from config_io import Budget, load_budget
from ui.dialogs import close, dialog
from viz import category_name, md_text, usd


@dialog("Monthly goals")
def open_goals(year: int) -> None:
    goals_form(settings.apply_to(load_budget()), year, key="goals_dialog", columns=2)


def goals_form(budget: Budget, year: int, *, key: str, columns: int = 1, lately: dict[str, str] | None = None) -> None:
    """One amount a category. An amount set here holds from ``year`` on; earlier years keep
    theirs. Emptying one takes the category out of the budget. ``lately`` is what each
    category has been costing, to set it against."""
    present = st.session_state[page_nav.CUBE_KEY].df["budget_cat"].dropna().unique()
    projects = {p.name for p in budget.projects}
    names = [c for c in known_categories(budget, present) if c not in projects]
    now = {c: budget.goal(c, year) for c in names}
    ui.note(f"{usd(sum(g for g in now.values() if g))} a month, {usd(sum(g for g in now.values() if g) * 12)} a year. Changes hold from {year} on.")
    with st.form(key, border=False):
        entered, beside = {}, lately or {}
        with st.container(key=f"goalrows_{key}"):
            for start in range(0, len(names), columns):
                for column, name in zip(st.columns(columns, gap="large"), names[start:start + columns]):
                    entered[name] = column.number_input(md_text(category_name(name)) + (f" *{beside[name]}*" if name in beside else ""), min_value=0.0, value=now[name], step=None, format="%.0f",
                                                        key=f"goal_{key}_{year}_{name}", placeholder="none")
        saved = st.form_submit_button("Save goals", type="primary")
    if saved:
        changed = {c: v for c, v in entered.items() if v != now[c]}
        if changed:
            settings.save_goals(changed, year)
        close()
        st.toast("Goals saved." if changed else "Nothing changed.")
        st.rerun()
