"""A row in a summary table opens the charges behind it."""
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._browser import assert_no_exception, component, first_cell, go, press_first_row, table_rows, wait_idle

pytestmark = pytest.mark.e2e


def _chip(page: Page, key: str):
    return page.locator(f".st-key-chip_{key}")


def _assert_landed_on_spending(page: Page) -> None:
    assert_no_exception(page)
    expect(page).to_have_url(re.compile(r"/spending"))


def test_given_a_budget_row_when_pressed_then_spending_filters_that_category(app):
    go(app, "Budget")
    press_first_row(app, "budget_pick")
    _assert_landed_on_spending(app)
    assert app.locator('[class*="st-key-chip_"]').count() >= 1


def test_given_a_month_table_row_when_pressed_then_spending_has_category_and_period(app):
    go(app, "Budget")
    press_first_row(app, "budget_grid")
    _assert_landed_on_spending(app)
    assert app.locator('[class*="st-key-chip_"]').count() >= 2


def test_given_a_category_on_month_when_pressed_then_spending_focuses_on_it(app):
    go(app, "Month")
    press_first_row(app, "month_categories")
    _assert_landed_on_spending(app)
    assert app.locator('[class*="st-key-chip_"]').count() >= 1


def test_given_a_cash_flow_row_when_pressed_then_spending_shows_that_period(app):
    go(app, "Cash flow")
    press_first_row(app, "cash_pick")
    _assert_landed_on_spending(app)
    assert app.locator('[class*="st-key-chip_"]').count() >= 1


def test_given_a_large_charge_when_pressed_then_spending_searches_its_merchant(app):
    go(app, "Month")
    press_first_row(app, "month_top")
    _assert_landed_on_spending(app)
    expect(_chip(app, "txn_search")).to_be_visible()


def test_given_a_repeating_charge_when_pressed_then_that_merchant_opens_on_the_same_page(app):
    go(app, "Merchants")
    cell = first_cell(table_rows(app, "recurring_pick").last)
    name = cell.inner_text().strip()
    cell.click()
    wait_idle(app)
    assert_no_exception(app)
    expect(component(app, "panel_merchant").get_by_role("heading", name=name)).to_be_visible()


def test_given_a_spending_row_when_pressed_then_the_focus_moves_and_its_chip_clears_it_for_good(app):
    press_first_row(app, "spend_grid_tier1")
    chip = _chip(app, "wheel_root")
    expect(chip).to_be_visible()
    chip.get_by_role("button").click()
    wait_idle(app)
    expect(chip).to_have_count(0)


def test_given_one_month_of_a_category_when_pressed_then_the_list_is_that_month(app):
    cell = table_rows(app, "spend_grid_tier1").first.locator("td.cellact").first
    cell.click()
    wait_idle(app)
    assert app.locator('[class*="st-key-chip_"]').count() == 2
    assert_no_exception(app)
