"""Ticks, sorting and the dialogs in a real browser."""
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._browser import assert_no_exception, component, figure, first_cell, go, parts, segment, table_rows, wait_idle

pytestmark = pytest.mark.e2e


def _tick(page: Page, key: str, n: int) -> None:
    table_rows(page, key).nth(n).get_by_role("checkbox").click()
    wait_idle(page)


def _total(page: Page) -> float:
    return figure(page, "spend_figures", "Total")


def test_given_two_rows_ticked_then_the_actions_say_so(app):
    _tick(app, "spend_grid_tier1", 0)
    _tick(app, "spend_grid_tier1", 1)
    expect(app.get_by_text("2 ticked")).to_be_visible()
    expect(app.get_by_role("button", name="Leave out of totals")).to_be_visible()
    expect(app.get_by_role("button", name="Note for triage")).to_be_visible()


def test_given_a_row_left_out_then_the_total_drops_and_settings_brings_it_back(app):
    base = _total(app)
    _tick(app, "spend_grid_tier1", 0)
    app.get_by_role("button", name="Leave out of totals").click()
    wait_idle(app)
    assert _total(app) < base
    go(app, "Settings")
    app.get_by_role("button", name=re.compile("^Show all")).click()
    wait_idle(app)
    go(app, "Spending")
    assert _total(app) == base


def test_given_the_top_category_left_out_then_the_chart_drops_it_and_says_so(app, top_tier1):
    _tick(app, "spend_grid_tier1", 0)
    app.get_by_role("button", name="Leave out of totals").click()
    wait_idle(app)
    segment(app, "spend_as", "Treemap")
    expect(parts(app).first).to_be_visible()
    labels = [str(p.get_attribute("data-label")).lower() for p in parts(app).all()]
    assert top_tier1.lower() not in labels
    expect(app.get_by_text(re.compile("Hidden, not drawn"))).to_be_visible()
    go(app, "Settings")
    app.get_by_role("button", name=re.compile("^Show all")).click()
    wait_idle(app)


def test_given_a_ticked_row_when_noted_for_triage_then_the_form_opens(app):
    _tick(app, "spend_grid_tier1", 0)
    app.get_by_role("button", name="Note for triage").click()
    expect(app.get_by_role("dialog").get_by_role("heading", name="Note for triage")).to_be_visible()
    assert_no_exception(app)


def test_given_a_charge_when_fix_is_pressed_then_its_dialog_opens_and_closes_for_good(app):
    table_rows(app, "spend_list").first.get_by_role("button", name=re.compile("Fix")).click()
    dialog = app.get_by_role("dialog")
    expect(dialog.get_by_role("heading", name="Fix")).to_be_visible()
    app.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    app.locator(".st-key-txn_detail").get_by_text("Reasons").click()
    wait_idle(app)
    expect(dialog).to_have_count(0)


def test_given_the_amount_header_when_pressed_then_the_whole_list_is_sorted_by_it(app):
    component(app, "spend_list").get_by_role("button", name=re.compile("^Amount")).click()
    wait_idle(app)
    heads = component(app, "spend_list").locator("thead th")
    at = next(i for i, text in enumerate(heads.all_inner_texts()) if text.startswith("Amount"))
    expect(heads.nth(at)).to_have_attribute("aria-sort", "descending")
    cells = component(app, "spend_list").locator(f"tbody td:nth-child({at + 1})").all_inner_texts()[:5]
    amounts = [float(re.sub(r"[$,]", "", t).replace("\u2212", "-")) for t in cells]
    assert amounts == sorted(amounts, reverse=True)


def test_given_a_merchant_row_when_pressed_then_the_detail_follows(app):
    go(app, "Merchants")
    second = table_rows(app, "merchant_pick").nth(1)
    name = first_cell(second).inner_text().strip()
    first_cell(second).click()
    wait_idle(app)
    expect(component(app, "panel_merchant").get_by_role("heading", name=name)).to_be_visible()


@pytest.mark.parametrize("view, path", [("Rules", "rules"), ("Conflicts", "data-issues"), ("Settings", "settings")])
def test_given_a_page_in_the_sidebar_when_chosen_then_it_opens(app, view, path):
    go(app, view)
    assert_no_exception(app)
    assert app.url.rstrip("/").endswith(path)
