"""Settings: how the app opens and counts, the monthly amounts, and what is behind the
figures: accounts, rows left out, rules, files and checks."""
from __future__ import annotations

import html
from datetime import date
from pathlib import Path

import streamlit as st

import page_nav
import rules_bridge
import settings
import state
import ui
from budget_model import load_budget_model
from config_io import DATA_ROOT, Budget
from cube import Cube
from ui.bar import ACCOUNT_WORDS, PERIOD_KEY, Bar, day
from viz import category_name, first_names, num, plural, usd
from views._goals import goals_form
from views.budget import AVERAGING_LABELS, latest_averages
from views.qc import checks_table, health, sheet_state, tie_out, verdict
from views.rules_view import table_of_rules

_COMPARE = {settings.LAST_MONTH: "Last month", settings.AVERAGE_MONTH: "Average", settings.LAST_YEAR: "Last year"}
_TRAILING = (3, 6, 12)
_RULES_SHOWN = 12


def render(cube: Cube, qc: dict, budget: Budget, window: int, bar: Bar) -> None:
    bar.title("Settings")
    with st.container(key="content"):
        left, middle, right = st.columns(3)
        with left:
            _view(budget)
            _amounts(cube, budget, window, bar)
        with middle:
            _accounts(cube)
            _left_out(cube)
            _rules(cube)
        with right:
            _data(cube, qc, bar)


def _row(key: str, name: str):
    """A setting's line: its name, and a place at the right end for its control."""
    line = st.container(key=f"setrow_{key}", horizontal=True, vertical_alignment="center", gap="small")
    line.html(f'<span class="setname">{name}</span>', width="stretch")
    return line


def _value(key: str, name: str, value: str) -> None:
    _row(key, name).html(f'<span class="setvalue">{html.escape(value)}</span>', width="content")


def _keep(name: str, value, *, forget: tuple[str, ...] = ()) -> None:
    """Save a changed setting and redraw the whole app with it. ``forget`` names the choices
    made on the pages, which would otherwise outlast the new default."""
    if value == settings.get(name):
        return
    settings.save(name, value)
    for key in forget:
        st.session_state.pop(key, None)
    st.rerun()


def _view(budget: Budget) -> None:
    with ui.panel("set_view", "View"):
        opens = settings.CHOICES["opens_on"]
        _keep("opens_on", _row("opens_on", "Opens on").selectbox("Opens on", opens, index=opens.index(settings.get("opens_on")), key="set_opens_on", label_visibility="collapsed", width=170))
        periods = settings.CHOICES["period"]
        _keep("period", _row("period", "Period").selectbox("Period", periods, index=periods.index(settings.get("period")), key="set_period", label_visibility="collapsed", width=170), forget=(PERIOD_KEY,))
        _keep("compare", _row("compare", "Compare with").segmented_control("Compare with", list(_COMPARE), default=settings.get("compare"), required=True, format_func=_COMPARE.get,
                                                                          key="set_compare", label_visibility="collapsed", width="content"), forget=("month_compare",))
        averaging = _row("averaging", "Average over").segmented_control("Average over", list(AVERAGING_LABELS), default=budget.averaging, required=True, format_func=lambda a: AVERAGING_LABELS[a].capitalize(),
                                                                        key="set_averaging", label_visibility="collapsed", width="content")
        if averaging != budget.averaging:
            _keep("averaging", averaging, forget=("budget_averaging",))
        with _row("theme", "Theme").container(width="content"):
            ui.theme_picker(["/", *(f"/{url}" for url in page_nav.paths())])
        _keep("cents", _row("cents", "Show cents").toggle("Show cents", value=settings.get("cents"), key="set_cents", label_visibility="collapsed"))


def _amounts(cube: Cube, budget: Budget, window: int, bar: Bar) -> None:
    lately = {str(c): f"{window}-mo {num(v)}" for c, v in latest_averages(cube, budget, window, bar.spec()).items()}
    with ui.panel("set_goals", "Monthly goals"):
        trailing = _row("trailing", "Trailing average").segmented_control("Trailing average", sorted({*_TRAILING, window}), default=window, required=True, format_func=lambda n: f"{n} mo",
                                                                          key="set_trailing", label_visibility="collapsed", width="content")
        if trailing != window:
            _keep("trailing", trailing)
        with st.container(key="pad_set_goals"):
            goals_form(budget, bar.archive_end.year, key="set_goals", lately=lately)


def _accounts(cube: Cube) -> None:
    people = first_names(cube.distinct("person"))
    rows = cube.df.groupby(["account_name", "person", "account_type"], dropna=False).size().reset_index(name="n").sort_values(["person", "n"], ascending=[True, False])
    with ui.panel("set_accounts", "People and accounts", plural(len(rows), "account")):
        ui.table("set_account_rows", [ui.col("name", "Account", None, min=130), ui.col("who", "Person", 72), ui.col("type", "Type", 62), ui.col("n", "Charges", 70, "r")],
                 [{"id": str(i), "c": {"name": str(r["account_name"]), "who": people.get(str(r["person"]), str(r["person"])), "type": ACCOUNT_WORDS.get(r["account_type"], str(r["account_type"])).lower(),
                                       "n": f"{r['n']:,}"}} for i, r in enumerate(rows.to_dict("records"))], label="People and accounts", rh=30, maxh=270)


def _left_out(cube: Cube) -> None:
    df = cube.df
    out = df[df["flow"] == "excluded"]
    cards = out["atom"].str.contains("CREDIT_CARD_PAYMENT", na=False)
    apps = out["atom"].map(load_budget_model().needs_decision).astype(bool)
    hidden = state.hidden_rules()

    def total(rows) -> str:
        return f"{len(rows):,}, {usd(rows['abs_amount'].sum())}"

    with ui.panel("set_left", "Left out of totals", total(out)):
        _value("left_own", "Transfers between own accounts", total(out[~cards & ~apps]))
        _value("left_cards", "Card payments", total(out[cards]))
        waiting = out[apps & out["budget_cat"].isna() & (out["budget_edit_id"] == "")]
        line = _row("left_apps", "Money moved through payment apps")
        if len(waiting):
            if line.button(f"{len(waiting):,} to sort", key="set_sort_apps", type="tertiary"):
                page_nav.open_page("Review")
        else:
            line.html(f'<span class="setvalue">{total(out[apps])}</span>', width="content")
        line = _row("left_hidden", "Hidden shops and categories")
        if hidden:
            if line.button(f"Show all {len(hidden)}", key="clear_hidden", type="tertiary"):
                state.clear_hidden()
                st.rerun()
            event = ui.table("set_hidden", [ui.col("what", "Hidden", None, min=140), ui.col("sum", "Charges", 130, "r"), ui.col("x", "", 62, "r", kind="acts", sort=False)],
                             [{"id": str(i), "name": r["label"], "c": {"what": category_name(r["label"]), "sum": total(df[df[r["dim"]] == r["value"]]) if r["dim"] in df else "", "x": [{"id": "show", "v": "Show"}]}}
                              for i, r in enumerate(hidden)], label="Hidden shops and categories", rh=30, maxh=240)
            if event and event["type"] == "act":
                rule = hidden[int(event["id"])]
                state.unhide(rule["dim"], rule["value"])
                st.rerun()
        else:
            line.html('<span class="setvalue">none</span>', width="content")


def _rules(cube: Cube) -> None:
    err = rules_bridge.status()
    if err:
        with ui.panel("set_rules", "Rules"):
            ui.note(f"The rule tables are not available: {err}", "bad")
        return
    rules = sorted(table_of_rules(cube.df), key=lambda r: -r["now"])
    learned = sum(r["kind"] == "learned" for r in rules)

    def pick(event: dict) -> None:
        if event["type"] == "pick":
            st.session_state["_rule_shown"] = event["id"]

    with ui.panel("set_rules", "Rules", f"{len(rules) - learned:,} built in, {learned:,} learned"):
        event = ui.table("set_rule_rows", [ui.col("kind", "Kind", 66), ui.col("matches", "Matches", None, min=100), ui.col("category", "Category", 140), ui.col("does", "Does", 48), ui.col("now", "Now", 46, "r")],
                         [{"id": r["id"], "name": r["matches"], "c": {"kind": r["kind"], "matches": r["matches"], "category": r["category"], "does": r["does"], "now": ui.cell(f"{r['now']:,}", s=r["now"])}} for r in rules[:_RULES_SHOWN]],
                         pick=True, label="Rules", more=f"All {len(rules):,} rules" if len(rules) > _RULES_SHOWN else "", on_event=pick)
    if event and event["type"] in ("pick", "more"):
        page_nav.open_page("Rules")


def _data(cube: Cube, qc: dict, bar: Bar) -> None:
    sums, checks = tie_out(cube, bar.spec()), health(qc, *sheet_state())
    folder = str(DATA_ROOT).replace(str(Path.home()), "~", 1)
    facts = [("newest", "Newest charge", day(bar.archive_end, year=True)), ("oldest", "Oldest charge", day(bar.earliest, year=True)),
             ("count", "Transactions", f"{qc.get('n_transactions', 0):,}"), ("dropped", "Settled pending dropped", f"{qc.get('n_settled_pending_dropped', 0):,}"), ("folder", "Data folder", folder)]
    with ui.panel("set_data", "Data"):
        for key, name, value in facts:
            _value(key, name, value)
        with st.container(key="setrow_data_acts", horizontal=True, vertical_alignment="center", gap="small"):
            if st.button("Reload", key="set_reload"):
                page_nav.reload()
            with st.container(width="content"):
                ui.copy_button("set_report", "Copy the report", _report(facts, [*sums, *checks]))
    with ui.panel("set_checks", "Checks", verdict([*sums, *checks])) as panel:
        if panel.tools.button("Open", key="set_open_checks", type="tertiary"):
            page_nav.open_page("Checks")
        event = checks_table("set_check_rows", [*sums, *checks], pick=True)
    if event and event["type"] == "pick":
        page_nav.open_page("Conflicts" if event["id"] in ("conflicts", "left") else "Checks")


def _report(facts: list[tuple[str, str, str]], checks: list[dict]) -> str:
    return "\n".join([f"Household, {date.today():%Y-%m-%d}", *(f"{name}: {value}" for _, name, value in facts), "",
                      *(f"{'ok ' if c['ok'] else 'LOOK'} {c['name']}: {c['value']}" for c in checks)])
