"""Every page at every size: nothing overflows the window, and light and dark both apply."""
import pytest
from playwright.sync_api import expect

from tests.e2e._browser import assert_no_exception, open_app, wait_idle
from tests.ui._harness import _URLS, VIEWS

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("width", [390, 1100, 1920])
def test_given_a_window_width_when_each_page_opens_then_nothing_runs_off_the_side(page, app_server, width):
    page.set_viewport_size({"width": width, "height": 900})
    for view in VIEWS:
        open_app(page, f"{app_server}/{_URLS.get(view, view.lower().replace(' ', '-'))}")
        assert_no_exception(page)
        over = page.evaluate("() => { const m = document.querySelector('[data-testid=stMain]'); return m.scrollWidth - m.clientWidth; }")
        assert over <= 1, f"{view} is {over}px too wide at {width}"


def test_given_dark_chosen_in_settings_when_another_page_opens_then_it_is_dark(page, app_server):
    open_app(page, f"{app_server}/settings")
    page.get_by_role("radio", name="Dark", exact=True).click()
    page.wait_for_timeout(500)
    expect(page.locator(".st-key-topbar")).to_be_visible(timeout=45000)
    for path in ("", "/spending"):
        open_app(page, app_server + path)
        red = page.evaluate("() => +getComputedStyle(document.querySelector('.stApp')).backgroundColor.match(/\\d+/)[0]")
        assert red < 60, f"{path or '/'} is not dark"


def test_given_the_page_list_collapsed_then_the_page_takes_its_room_and_a_button_brings_it_back(page, app_server):
    page.set_viewport_size({"width": 1440, "height": 900})
    open_app(page, f"{app_server}/spending")
    main, side = page.get_by_test_id("stMain"), page.get_by_test_id("stSidebar")
    page.get_by_role("button", name="Collapse sidebar").click()
    page.wait_for_function("() => document.querySelector('[data-testid=stMain]').getBoundingClientRect().left < 2")
    assert main.bounding_box()["width"] >= 1438
    again = page.get_by_role("button", name="Expand sidebar")
    assert again.bounding_box()["y"] >= 0
    again.click()
    page.wait_for_function("() => document.querySelector('[data-testid=stMain]').getBoundingClientRect().left > 100")
    expect(side.get_by_role("link", name="Budget")).to_be_visible()


def test_given_a_phone_when_a_page_is_chosen_then_the_page_list_gets_out_of_the_way(page, app_server):
    page.set_viewport_size({"width": 390, "height": 844})
    open_app(page, f"{app_server}/spending")
    page.get_by_role("button", name="Expand sidebar").click()
    page.get_by_test_id("stSidebar").get_by_role("link", name="Budget").click()
    expect(page.locator(".st-key-budget_pick")).to_be_visible(timeout=15000)
    expect(page.get_by_role("button", name="Expand sidebar")).to_be_visible()


def test_given_cents_are_shown_then_no_number_is_cut_off(page, app_server):
    page.set_viewport_size({"width": 1440, "height": 900})
    open_app(page, f"{app_server}/settings")
    switch = page.locator(".st-key-set_cents label")
    switch.click()
    wait_idle(page)
    for path, key in (("", "month_categories"), ("spending", "spend_grid_tier1"), ("budget", "budget_pick"), ("cash-flow", "cash_pick")):
        open_app(page, f"{app_server}/{path}")
        numbers = page.locator(f".st-key-{key} td.r")
        expect(numbers.first).to_be_visible(timeout=15000)
        cut = numbers.evaluate_all("cells => cells.filter(c => c.scrollWidth > c.clientWidth + 1).map(c => c.innerText)")
        assert not cut, f"{path or 'month'} cuts off {cut[:5]}"
    open_app(page, f"{app_server}/settings")
    switch.click()
    wait_idle(page)
