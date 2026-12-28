"""Household spending: the Streamlit shell, its page list and what the pages share.

The server reads the local archive read-only and makes no network call.
Run with:  streamlit run app.py
"""
from __future__ import annotations

import functools
import html
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import streamlit as st
import yaml

import manual_edits
import page_nav
import settings
import state
import theme
from config_io import CONFIG_DIR, PERSONAL_CONFIG_DIR, load_app_config, load_budget
from cube import Cube
from data import MIRROR_CSV, build_cube, forget
from ingest.load import stat_source
from ui import attention, close_drawer_after_choice, icons
from ui.bar import Bar, day
from ui.dialogs import show_open
from views import budget as budget_view
from views import cashflow, corrections_view, data_issues_view, merchants, month, rules_view
from views import qc as qc_view
from views import settings_view, spending, suggestions
from views import signoff as signoff_view

st.set_page_config(page_title="Household", layout="wide", initial_sidebar_state="auto")


def _config_files() -> list[Path]:
    """The personal pair sits under the data root: looked for under CONFIG_DIR, an edit to
    them would silently never reach the cube."""
    return [*(CONFIG_DIR / name for name in ("taxonomy.yaml", "budget_model.yaml", "app.yaml")),
            *(PERSONAL_CONFIG_DIR / name for name in ("accounts.yaml", "budget.yaml"))]


def _config_signature(app) -> tuple:
    """Cache key: archive, intent log and config file stats (mtime/size)."""
    sig = [manual_edits.edits_sig()]
    for p in [*app.resolved_archive_paths, MIRROR_CSV]:
        try:
            sig.append(stat_source(p).cache_key)
        except FileNotFoundError:
            sig.append((str(p), 0.0, 0))
    for fp in _config_files():
        if fp.exists():
            s = fp.stat()
            sig.append((fp.name, s.st_mtime, s.st_size))
    return tuple(sig)


# Shared by every session and never written to: main() copies the frame before it flags rows.
@st.cache_resource(show_spinner="Reading transactions")
def _load(signature: tuple):
    # `signature` must NOT be underscore-prefixed: the cache skips hashing
    # `_`-named params, which would pin it to the first load forever.
    res = build_cube()
    return res.df, res.qc


def _kept(name: str, key: tuple, make: Callable[[], Any]) -> Any:
    """``make()``, remembered by this session until ``key`` changes."""
    held = st.session_state.get(f"_kept_{name}")
    if held is None or held[0] != key:
        held = st.session_state[f"_kept_{name}"] = (key, make())
    return held[1]


def _visible_cube(df) -> Cube:
    flagged = df.copy()
    flagged["hidden"] = state.hidden_mask(flagged)
    return Cube(flagged)


GROUPS = [["Month", "Spending", "Budget", "Merchants", "Cash flow"],
          ["Review", "Suggestions", "Conflicts"],
          ["Overrides", "Rules", "Checks", "Settings"]]
_PATHS = {"Conflicts": "data-issues"}


def main() -> None:
    theme.apply()
    try:
        _run()
    except yaml.YAMLError as error:
        for fp in _config_files():
            _say_if_damaged(fp)
        raise error


def _say_if_damaged(fp: Path) -> None:
    if not fp.exists():
        return
    try:
        _ = yaml.safe_load(fp.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f"Line {mark.line + 1}: " if mark else ""
        attention(f"{fp.name} cannot be read", f"{where}{getattr(error, 'problem', None) or error}. Correct the file, then reload the page.\n{fp}", tone="bad")
        st.stop()


def _run() -> None:
    app = load_app_config()
    missing = [p for p in app.resolved_archive_paths if not Path(p).exists()]
    if missing:
        attention("Archive not found", "\n".join(missing), tone="bad")
        st.stop()
    signature = _config_signature(app)
    df, qc = _load(signature)
    if df.empty:
        attention("No transactions", "The archive holds none for the accounts in accounts.yaml.")
        st.stop()

    hidden = tuple((r["dim"], str(r["value"])) for r in state.hidden_rules())
    cube = _kept("cube", (signature, hidden), lambda: _visible_cube(df))
    df = cube.df
    st.session_state[page_nav.CUBE_KEY] = cube
    budget = settings.apply_to(load_budget())
    window = settings.get("trailing") or app.trailing_avg_months
    dates = df["date_resolved"].dropna()
    earliest, anchor = _d(dates.min()), _d(dates.max())
    to_review = _kept("review", (signature, hidden), lambda: signoff_view.queue(df))
    counts = {"Review": len(to_review), "Suggestions": len(suggestions.pending(df)),
              "Conflicts": data_issues_view.count()}

    def bar() -> Bar:
        return Bar(cube, earliest, anchor)

    renders: dict[str, Callable[[], None]] = {
        "Month": lambda: month.render(cube, bar(), budget, counts["Review"], to_review),
        "Spending": lambda: spending.render(cube, bar(), budget),
        "Budget": lambda: budget_view.render(cube, bar(), budget, window),
        "Merchants": lambda: merchants.render(cube, bar()),
        "Cash flow": lambda: cashflow.render(cube, bar()),
        "Review": lambda: signoff_view.render(df, to_review, budget, bar()),
        "Suggestions": lambda: suggestions.render(df, bar()),
        "Conflicts": lambda: data_issues_view.render(df, budget, bar()),
        "Overrides": lambda: corrections_view.render(bar()),
        "Rules": lambda: rules_view.render(df, bar()),
        "Checks": lambda: qc_view.render(cube, qc, bar()),
        "Settings": lambda: settings_view.render(cube, qc, budget, window, bar()),
    }
    pages = {name: st.Page(functools.partial(_page, name, renders[name], signature), title=name,
                           url_path=_PATHS.get(name, name.lower().replace(" ", "-")), default=name == "Month")
             for name in renders}
    old = st.Page(lambda: st.switch_page(pages["Month"]), title="Month", url_path="overview")
    page = st.navigation([*pages.values(), old], position="hidden")
    page_nav.register(pages, reload)
    _follow_old_view_link(pages)
    _open_on_the_chosen_page(pages, page)
    _sidebar(pages, page, counts, anchor)
    page.run()


def _page(name: str, render: Callable[[], None], signature: tuple) -> None:
    """A page redraws by itself on its own clicks; the shell joins in only when the data
    under it has changed."""
    @st.fragment
    def body() -> None:
        if _config_signature(load_app_config()) != signature:
            st.rerun()
        render()
        show_open()

    with st.container(key=f"page_{icons.slug(name).removeprefix('nav_')}"):
        body()


VIEW_KEY = "view"
# Views that became part of another page, for bookmarks made before they did.
_OLD_VIEWS = {"Drilldown": "Spending", "Transactions": "Spending", "Overview": "Month", "Data issues": "Conflicts"}


def _follow_old_view_link(pages: dict) -> None:
    asked = st.query_params.get(VIEW_KEY)
    if asked is None:
        return
    st.session_state["_opened"] = True
    del st.query_params[VIEW_KEY]
    target = pages.get(_OLD_VIEWS.get(asked, asked))
    if target is not None:
        st.switch_page(target)


def _open_on_the_chosen_page(pages: dict, page) -> None:
    if st.session_state.get("_opened"):
        return
    st.session_state["_opened"] = True
    chosen = settings.get("opens_on")
    if page is pages["Month"] and chosen != "Month":
        st.switch_page(pages[chosen])


def _sidebar(pages: dict, here, counts: dict[str, int], anchor: date) -> None:
    with st.sidebar.container(key="side"):
        st.html('<div class="brand">Household</div>')
        for group in GROUPS:
            if group is not GROUPS[0]:
                st.html("<hr>")
            for name in group:
                n = counts.get(name)
                with st.container(key=icons.slug(name)):
                    with st.container(key=f"here_{name}") if pages[name] is here else st.container():
                        st.page_link(pages[name], label=f"{name} **{n:,}**" if n else name, width="stretch")
        with st.container(key="sidefoot"):
            st.html(f'<div class="asof">Data to {html.escape(day(anchor, year=True))}</div>')
            if st.button("Reload", key="reload", type="tertiary"):
                reload()
            close_drawer_after_choice()


def reload() -> None:
    """Read the archive and the configuration from disk again."""
    _load.clear()
    forget()
    for name in [k for k in st.session_state if str(k).startswith("_kept_")]:
        del st.session_state[name]
    st.rerun()


def _d(iso: str) -> date:
    return date.fromisoformat(iso[:10])


if __name__ == "__main__":
    main()
