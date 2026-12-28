"""Filters and grouping actually reshape the views (and never crash)."""
from datetime import date, timedelta

import settings
from tests.ui._harness import data, figure, go, money_to_f, press, rows, widget


def test_given_merchant_grouping_when_selected_then_table_groups_by_merchant(at):
    widget(at.segmented_control, key="spend_level").set_value("merchant").run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert data(at, "spend_grid_merchant")["columns"][0]["t"] == "Merchant"


def _total(at) -> float:
    return money_to_f(figure(at, "spend_figures", "Total"))


def test_given_person_filter_when_applied_then_total_narrows(at, cube_df):
    base = _total(at)
    spend = cube_df[cube_df["flow"] == "spend"]
    top_person = spend.groupby("person")["spend"].sum().idxmax()
    widget(at.segmented_control, key="f_person").set_value(top_person).run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert 0 < _total(at) <= base + 1


def test_given_a_person_when_another_page_opens_then_the_filter_holds(at, cube_df):
    person = cube_df["person"].dropna().iloc[0]
    widget(at.segmented_control, key="f_person").set_value(person).run()
    go(at, "Cash flow")
    assert widget(at.segmented_control, key="f_person").value == person


def test_given_narrowed_date_range_when_applied_then_total_shrinks_or_holds(at, cube_df):
    base = _total(at)
    dates = cube_df["date_resolved"].dropna().astype(str)
    dmin, dmax = date.fromisoformat(dates.min()[:10]), date.fromisoformat(dates.max()[:10])
    start = max(dmin, dmax - timedelta(days=30))
    widget(at.radio, key="f_period").set_value("Custom").run()
    widget(at.date_input, key="f_range").set_value((start, dmax)).run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert 0 <= _total(at) <= base + 1


def test_given_income_flow_when_selected_then_the_page_is_about_income(at):
    widget(at.radio, key="f_flow").set_value("income").run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert data(at, "spend_figures")["figures"][0]["label"] == "Income"


def test_given_a_default_period_in_settings_when_spending_opens_then_it_uses_it(boot_app):
    settings.save("period", "Last month")
    assert widget(boot_app("Spending").radio, key="f_period").value == "Last month"


def test_given_show_cents_when_turned_on_then_totals_carry_them(boot_app):
    at = boot_app("Settings")
    widget(at.toggle, key="set_cents").set_value(True).run()
    assert not at.exception and settings._read()["cents"]
    go(at, "Spending")
    assert "." in figure(at, "spend_figures", "Total")


def test_given_a_goal_saved_in_settings_when_budget_opens_then_the_line_has_it(boot_app):
    at = boot_app("Settings")
    box = widget(at.number_input, key_prefix="goal_set_goals_")
    category = box.key.rsplit("_", 1)[1]
    box.set_value(1234.0)
    widget(at.button, label="Save goals").click().run()
    assert not at.exception, [str(e.value) for e in at.exception]
    go(at, "Budget")
    assert rows(at, "budget_pick")[category]["goal"]["v"] == "1,234"


def test_given_reload_when_pressed_then_the_page_still_renders(at):
    press(at, "reload")
    assert _total(at) > 0
