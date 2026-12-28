"""Drill (wheel_root) state: breadcrumb/zoom navigation and its crash guards.

The path behind each part of the chart is unit-tested in tests/test_drilldown.py. Here
``wheel_root`` is mostly set directly, which is exactly the state a press produces, and
everything downstream of it is tested.
"""
import pytest

from cube import CATEGORY_LEVELS
from page_nav import NAV_KEY
from views.spending import BUDGET_KEY, PERIOD_KEY, ROOT_KEY

from viz import category_name

from tests.ui._harness import data, go, says, send, texts, widget


def _top_full_path(cube_df) -> list:
    """Deepest-spend path with all five levels present (tier0 → merchant)."""
    rows = cube_df[(cube_df["flow"] == "spend") & (cube_df["spend"] > 0)]
    for c in CATEGORY_LEVELS:
        rows = rows[rows[c].notna() & (rows[c] != "")]
    r = rows.sort_values("spend", ascending=False).iloc[0]
    return [r[c] for c in CATEGORY_LEVELS]


def _listed(at) -> int:
    """How many charges the list's header says it holds."""
    header = [t for t in texts(at) if t.startswith('<div class="pnote">')][-1]
    return int(header.split("<span>")[-1].split(",")[0].split(" ")[0].replace(",", ""))


def _as_treemap(at) -> None:
    widget(at.segmented_control, key="spend_as").set_value("Treemap").run()
    assert not at.exception, [str(e.value) for e in at.exception]


def _narrowed_to(at) -> list[str]:
    return [b.label for b in at.button if (b.key or "").startswith("chip_")]


def test_given_the_treemap_when_a_part_is_pressed_then_the_drill_moves_into_it(at):
    _as_treemap(at)
    nodes = data(at, "spend_hierarchy")["nodes"]
    top = next(n for n in nodes if n["parent"] is None)
    send(at, "spend_hierarchy", type="pick", id=top["id"])
    assert len(at.session_state[ROOT_KEY]) == 1


def test_given_drilled_root_when_rendered_then_breadcrumb_and_detail_follow(at, cube_df):
    path = _top_full_path(cube_df)[:2]
    _as_treemap(at)
    at.session_state[ROOT_KEY] = path
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    crumbs = [b.label for b in at.button if (b.key or "").startswith("crumb_")]
    assert crumbs[0] == "All" and category_name(path[1]) in crumbs[2], crumbs
    expected = cube_df[(cube_df["flow"] == "spend") & (cube_df["tier0"] == path[0]) & (cube_df["tier1"] == path[1])]
    assert _listed(at) == len(expected), "the list does not follow the drill root"


def test_given_drilled_root_when_zoom_out_clicked_then_root_pops_one_level(at, cube_df):
    path = _top_full_path(cube_df)[:2]
    _as_treemap(at)
    at.session_state[ROOT_KEY] = path
    at.run()
    widget(at.button, label="Zoom out").click()
    at.run()
    assert at.session_state[ROOT_KEY] == path[:1]


def test_given_deepest_drill_when_rendered_then_no_degenerate_chart_crash(at, cube_df):
    # Regression: a full-depth root used to build a single-node chart that
    # crashed the component and snapped the drill back to the top.
    _as_treemap(at)
    at.session_state[ROOT_KEY] = _top_full_path(cube_df)
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert says(at, "This is the deepest level")


def test_given_stale_root_when_rendered_then_root_resets_to_top(at):
    # e.g. a recategorize run renamed the category a previous session drilled into
    _as_treemap(at)
    at.session_state[ROOT_KEY] = ["NO_SUCH_TIER0", "NO_SUCH_TIER1"]
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert at.session_state[ROOT_KEY] == []


def test_given_a_focus_and_a_search_when_rendered_then_the_list_is_their_intersection(at, cube_df):
    path = _top_full_path(cube_df)[:2]
    in_focus = cube_df[(cube_df["flow"] == "spend") & (cube_df[CATEGORY_LEVELS[0]] == path[0])
                       & (cube_df[CATEGORY_LEVELS[1]] == path[1])]
    merchant = in_focus["merchant"].mode().iat[0]
    at.session_state[ROOT_KEY] = path
    at.run()

    without_search = _listed(at)
    widget(at.text_input, key="txn_search").set_value(merchant).run()

    assert not at.exception, [str(e.value) for e in at.exception]
    assert "chip_txn_search" in [b.key for b in at.button]
    assert 0 < _listed(at) <= without_search


def test_given_a_search_chip_when_pressed_then_the_search_clears_and_the_focus_stays(at, cube_df):
    path = _top_full_path(cube_df)[:2]
    at.session_state[ROOT_KEY] = path
    at.run()
    widget(at.text_input, key="txn_search").set_value("a").run()

    widget(at.button, key="chip_txn_search").click()
    at.run()

    assert widget(at.text_input, key="txn_search").value == ""
    assert at.session_state[ROOT_KEY] == path


def _nav(**over):
    return {"page": "Spending", "focus": [], "filters": {"search": "", "budget_cat": None},
            "period": None, **over}


def test_given_a_pending_nav_when_spending_opens_then_focus_and_period_apply_and_stay_until_cleared(
        at, cube_df):
    path = _top_full_path(cube_df)[:2]
    in_focus = cube_df[(cube_df["flow"] == "spend") & (cube_df["tier1"] == path[1])]
    month = in_focus["month"].max()
    at.session_state[NAV_KEY] = _nav(focus=path, period=(f"{month}-01", f"{month}-28", "A month"))
    go(at, "Spending")

    assert NAV_KEY not in at.session_state
    assert at.session_state[ROOT_KEY] == path
    assert any("A month" in label for label in _narrowed_to(at))

    at.run()
    assert any("A month" in label for label in _narrowed_to(at))

    widget(at.button, key=f"chip_{PERIOD_KEY}").click()
    at.run()
    assert not any("A month" in label for label in _narrowed_to(at))
    assert at.session_state[ROOT_KEY] == path


def test_given_a_budget_filter_nav_when_spending_opens_then_only_that_category_is_listed(at, cube_df):
    category = "Dining Out"
    expected = cube_df[cube_df["budget_cat"] == category]
    if expected.empty:
        pytest.skip("no Dining Out rows in the archive")
    at.session_state[NAV_KEY] = _nav(filters={"search": "", "budget_cat": category})
    go(at, "Spending")

    assert f"chip_{BUDGET_KEY}" in [b.key for b in at.button]
    assert at.session_state[BUDGET_KEY] == category
    widget(at.button, key=f"chip_{BUDGET_KEY}").click()
    at.run()
    assert at.session_state[BUDGET_KEY] is None


def test_given_a_search_nav_when_spending_opens_then_the_search_box_holds_it(at):
    at.session_state[NAV_KEY] = _nav(filters={"search": "acme", "budget_cat": None})
    go(at, "Spending")
    assert widget(at.text_input, key="txn_search").value == "acme"


def test_given_a_subcategory_filter_when_spending_opens_then_exactly_its_rows_are_listed(at, cube_df):
    rows = cube_df[(cube_df["flow"] == "spend") & cube_df["tier2"].notna()]
    value = rows["tier2"].mode().iat[0]
    at.session_state[NAV_KEY] = _nav(filters={"search": "", "budget_cat": None, "level": ("tier2", value)},
                                     period=(rows["date_resolved"].min(), rows["date_resolved"].max(), "all"))
    go(at, "Spending")

    assert _listed(at) == (rows["tier2"] == value).sum()
    assert any(category_name(value) in label for label in _narrowed_to(at))
