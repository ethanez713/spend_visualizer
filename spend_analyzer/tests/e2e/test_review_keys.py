"""Review by keyboard: the keys act on the shop shown, and never while something is typed."""
import pytest
from playwright.sync_api import Page, expect

from tests.e2e._browser import component, go, wait_idle

pytestmark = pytest.mark.e2e


@pytest.fixture
def review(app):
    go(app, "Review")
    expect(component(app, "so_pad").get_by_role("heading")).to_be_visible()
    return app


def _shop(page: Page) -> str:
    return component(page, "so_pad").get_by_role("heading").inner_text()


def _wait_for_shop(page: Page, name: str) -> None:
    expect(component(page, "so_pad").get_by_role("heading", name=name, exact=True)).to_be_visible(timeout=15000)
    wait_idle(page)


def test_given_the_arrows_when_pressed_then_the_shop_moves_and_comes_back(review):
    first = _shop(review)
    review.keyboard.press("ArrowDown")
    expect(component(review, "so_pad").get_by_role("heading")).not_to_have_text(first)
    wait_idle(review)
    review.keyboard.press("ArrowUp")
    _wait_for_shop(review, first)


def test_given_enter_then_z_when_pressed_then_the_shop_is_signed_off_and_back(review):
    first = _shop(review)
    review.keyboard.press("Enter")
    expect(component(review, "so_pad").get_by_role("heading")).not_to_have_text(first, timeout=15000)
    wait_idle(review)
    review.keyboard.press("z")
    expect(component(review, "so_shop_pick").get_by_text(first, exact=True)).to_be_visible(timeout=15000)


def test_given_a_number_when_pressed_then_that_line_is_chosen_and_nothing_is_saved_yet(review):
    first = _shop(review)
    review.keyboard.press("2")
    expect(component(review, "so_pad").locator(".line-choice").nth(1)).to_have_attribute("aria-pressed", "true")
    assert _shop(review) == first


def test_given_the_other_box_when_typed_in_then_the_keys_are_text(review):
    first = _shop(review)
    review.keyboard.press("/")
    review.keyboard.type("s2z")
    wait_idle(review)
    assert _shop(review) == first
    expect(component(review, "so_pad").get_by_label("Other budget line")).to_have_value("s2z")


def test_given_a_note_field_when_typed_in_then_the_keys_are_text(review):
    first = _shop(review)
    note = component(review, "so_rows").locator("input.note").first
    note.click()
    review.keyboard.type("sz1")
    assert _shop(review) == first and note.input_value() == "sz1"


def test_given_another_page_when_a_review_key_is_pressed_then_nothing_happens(review):
    go(review, "Rules")
    review.keyboard.press("Enter")
    review.keyboard.press("s")
    wait_idle(review)
    go(review, "Review")
    expect(component(review, "so_pad").get_by_role("heading")).to_be_visible()
