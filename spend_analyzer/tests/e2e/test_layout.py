"""Every page at every size: nothing overflows the window, and light and dark both apply."""
import pytest
from playwright.sync_api import expect

from tests.e2e._browser import assert_no_exception, open_app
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
