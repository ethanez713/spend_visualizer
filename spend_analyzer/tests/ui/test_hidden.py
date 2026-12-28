"""The hide/unhide flow: view-layer only, totals exclude hidden, fully reversible."""
import pytest

import state
from tests.ui._harness import amount, figure, go, press, rows, send, value
from viz import usd


def _categories(at) -> dict[str, float]:
    return {i: amount(c["total"]) for i, c in rows(at, "spend_grid_tier1").items()}


def _total(at) -> str:
    return figure(at, "spend_figures", "Total")


@pytest.fixture
def top(at):
    """Hide the largest category the way a person does: tick it, then the button."""
    before = _categories(at)
    name = max(before, key=before.get)
    send(at, "spend_grid_tier1", type="check", ids=[name], seq=1)
    press(at, "hidebtn_tier1")
    return name, before


def test_given_top_category_hidden_when_rerun_then_total_excludes_it(at, top):
    name, before = top
    assert _total(at) == usd(sum(before.values()) - before[name])
    assert value(rows(at, "spend_grid_tier1")[name]["share"]) == "hidden"


def test_given_a_shop_hidden_when_grouped_by_category_then_the_rows_still_add_up_to_the_total(at, cube_df):
    spend = cube_df[cube_df["flow"] == "spend"]
    shop = spend.groupby("merchant_id")["spend"].sum().idxmax()
    at.session_state[state.HIDDEN_KEY] = [{"dim": "merchant_id", "value": shop, "label": "a shop"}]
    at.run()
    left = spend[spend["merchant_id"] != shop]["spend"].sum()
    assert _total(at) == usd(left)
    assert abs(sum(_categories(at).values()) - left) < 0.01


def test_given_hidden_category_when_shown_again_in_settings_then_total_restored(at, top):
    go(at, "Settings")
    send(at, "set_hidden", type="act", id="0", act="show")
    assert at.session_state[state.HIDDEN_KEY] == []
    go(at, "Spending")
    assert _total(at) == usd(sum(top[1].values()))


def test_given_multiple_hidden_when_show_all_clicked_then_all_restored(at):
    names = list(_categories(at))[:2]
    send(at, "spend_grid_tier1", type="check", ids=names, seq=1)
    press(at, "hidebtn_tier1")
    assert len(at.session_state[state.HIDDEN_KEY]) == 2
    go(at, "Settings")
    press(at, "clear_hidden")
    assert at.session_state[state.HIDDEN_KEY] == []
