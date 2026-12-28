"""Playwright helpers: idle-waits and the app's own components, whose shadow roots
Playwright's locators see through."""
from __future__ import annotations

import re

from playwright.sync_api import Locator, Page, expect

_CRUMB_BUTTONS = 'div[class*="st-key-crumb_"] button'
_RUNNING = '.stApp[data-test-script-state="running"]'


def open_app(page: Page, url: str) -> None:
    page.goto(url)
    expect(page.locator(".st-key-topbar")).to_be_visible(timeout=45000)
    wait_idle(page)


def wait_idle(page: Page, runs: int = 4) -> None:
    """Wait until Streamlit stops (re)running — reruns can chain."""
    for _ in range(runs):
        try:
            page.wait_for_selector(_RUNNING, state="attached", timeout=700)
        except Exception:
            return  # no (further) run started
        page.wait_for_selector(_RUNNING, state="detached", timeout=60000)


def go(page: Page, view: str) -> None:
    page.get_by_test_id("stSidebar").get_by_role("link", name=re.compile(rf"^{re.escape(view)}\b")).click()
    wait_idle(page)


def component(page: Page, key: str) -> Locator:
    return page.locator(f".st-key-{key}")


def table_rows(page: Page, key: str) -> Locator:
    return component(page, key).locator("tbody tr")


def press_first_row(page: Page, key: str) -> None:
    first_cell(table_rows(page, key).first).click()
    wait_idle(page)


def first_cell(at: Locator) -> Locator:
    """A row's first cell that is not its tick."""
    return at.locator("td:not(.tickcell)").first


def segment(page: Page, key: str, name: str) -> None:
    component(page, key).get_by_role("radio", name=name, exact=True).click()
    wait_idle(page)


def parts(page: Page) -> Locator:
    """The parts of the treemap or the wheel, in the order drawn."""
    return component(page, "spend_hierarchy").locator(".sector")


def press_part(page: Page, at: Locator) -> str:
    """Press a part of the chart and wait for the drill to land: the trail changes."""
    before, label = breadcrumbs(page), str(at.get_attribute("data-label"))
    at.press("Enter")
    page.wait_for_function(
        "([sel, prev]) => JSON.stringify([...document.querySelectorAll(sel)].map(e => e.innerText.trim())) !== JSON.stringify(prev)",
        arg=[_CRUMB_BUTTONS, before], timeout=15000)
    wait_idle(page)
    return label


def breadcrumbs(page: Page) -> list[str]:
    return [t.strip() for t in page.locator(_CRUMB_BUTTONS).all_inner_texts()]


def expect_chips(page: Page, at_least: int) -> None:
    expect(page.locator('[class*="st-key-chip_"]').nth(at_least - 1)).to_be_visible(timeout=15000)


def _press_until_gone(page: Page, button: Locator) -> None:
    button.click()
    expect(button).to_have_count(0, timeout=15000)
    wait_idle(page)


def leave_out_ticked(page: Page) -> None:
    _press_until_gone(page, page.get_by_role("button", name="Leave out of totals"))


def show_all_again(page: Page) -> None:
    _press_until_gone(page, page.get_by_role("button", name=re.compile("^Show all")))


def assert_no_exception(page: Page) -> None:
    exc = page.locator('[data-testid="stException"]')
    assert exc.count() == 0, f"app rendered an exception: {exc.first.inner_text()[:500]}"


def figure(page: Page, key: str, label: str) -> float:
    """A total from a page's figure strip, as a number."""
    item = component(page, key).locator(".figure").filter(has=page.get_by_text(label, exact=True)).first
    value = item.locator("b").inner_text()
    return float(re.sub(r"[$,]", "", value).replace("\u2212", "-"))
