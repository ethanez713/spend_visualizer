"""Opening one page from a row on another: a pick writes a pending navigation, and the target
page applies and clears it before creating its widgets."""
from __future__ import annotations

from collections.abc import Callable

import streamlit as st

_PAGES_KEY = "_pages"
_RELOAD_KEY = "_reload"
NAV_KEY = "_nav"
CUBE_KEY = "_cube"
MERCHANT_KEY = "_merchant_shown"


def register(pages: dict, reload: Callable[[], None]) -> None:
    st.session_state[_PAGES_KEY] = pages
    st.session_state[_RELOAD_KEY] = reload


def reload() -> None:
    st.session_state[_RELOAD_KEY]()


def paths() -> list[str]:
    return [page.url_path for page in st.session_state[_PAGES_KEY].values() if page.url_path]


def narrow_spending(*, focus: list | None = None, search: str = "", budget_cat: str | None = None,
                    level: tuple[str, str] | None = None,
                    period: tuple[str, str, str] | None = None) -> None:
    """What Spending should show on its next run. ``level`` is a category column and the
    value to keep, for a value that sits under several parents."""
    st.session_state[NAV_KEY] = {
        "focus": focus or [], "period": period,
        "filters": {"search": search, "budget_cat": budget_cat, "level": level}}


def open_spending(*, focus: list | None = None, search: str = "", budget_cat: str | None = None,
                  period: tuple[str, str] | None = None, period_label: str = "") -> None:
    narrow_spending(focus=focus, search=search, budget_cat=budget_cat,
                    period=(*period, period_label) if period else None)
    open_page("Spending")


def open_page(name: str) -> None:
    st.switch_page(st.session_state[_PAGES_KEY][name])


def open_merchant(name: str) -> None:
    st.session_state[MERCHANT_KEY] = name
    open_page("Merchants")
