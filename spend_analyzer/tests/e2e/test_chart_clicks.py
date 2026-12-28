"""Real presses on the treemap and the wheel: each lands on the path pressed, going back
goes back, and it stays there."""
import re

import pytest
from playwright.sync_api import expect

from tests.e2e._browser import assert_no_exception, breadcrumbs, component, parts, press_part, segment, wait_idle

pytestmark = pytest.mark.e2e


@pytest.fixture(params=["Treemap", "Wheel"])
def chart(app, request):
    segment(app, "spend_as", request.param)
    expect(parts(app).first).to_be_visible()
    return app


def test_given_the_chart_when_shown_then_it_fills_its_panel_and_names_its_parts(chart):
    box = component(chart, "spend_hierarchy").bounding_box()
    assert box["width"] > 400 and box["height"] > 400, box
    assert parts(chart).count() >= 5
    assert_no_exception(chart)


def test_given_the_chart_when_a_part_is_pressed_then_the_page_moves_to_it(chart):
    label = press_part(chart, parts(chart).first)
    crumbs = breadcrumbs(chart)
    assert crumbs[0] == "All" and crumbs[-1] == label, crumbs
    expect(component(chart, "panel_transactions").get_by_role("heading", name=re.compile(re.escape(label)))).to_be_visible()


def test_given_a_drill_when_pressed_again_then_it_goes_deeper(chart):
    press_part(chart, parts(chart).first)
    depth = len(breadcrumbs(chart))
    label = press_part(chart, parts(chart).first)
    assert len(breadcrumbs(chart)) > depth and breadcrumbs(chart)[-1] == label


def test_given_a_drill_when_zoomed_out_then_it_goes_up_one_and_stays(chart):
    press_part(chart, parts(chart).first)
    drilled = breadcrumbs(chart)
    chart.get_by_role("button", name="Zoom out").click()
    wait_idle(chart)
    assert breadcrumbs(chart) == drilled[:-1]
    chart.locator(".st-key-txn_detail").get_by_text("Reasons").click()  # an unrelated rerun
    wait_idle(chart)
    assert breadcrumbs(chart) == drilled[:-1], "the last press fired again after a rerun"


def test_given_a_drill_when_the_first_crumb_is_pressed_then_back_to_the_top(chart):
    press_part(chart, parts(chart).first)
    chart.locator(".st-key-crumb_0 button").click()
    wait_idle(chart)
    assert breadcrumbs(chart) == ["All"] and parts(chart).count() >= 5


def test_given_a_shorter_period_when_chosen_then_the_list_closes_and_the_chart_redraws(chart):
    chart.get_by_role("button", name=re.compile("^Period")).click()
    chart.get_by_text("Last 3 months", exact=True).click()
    wait_idle(chart)
    expect(chart.get_by_test_id("stPopoverBody")).to_have_count(0)
    assert_no_exception(chart)
    assert parts(chart).count()
