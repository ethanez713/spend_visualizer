"""Regression: a click on any chart sector must resolve to a filterable (non-empty) slice.

The treemap/sunburst "crash + snap back to top" bug: sector paths were stored humanized
(atom 'FOOD AND DRINK COFFEE') while _drill_filter matches the raw column
('FOOD_AND_DRINK_COFFEE'), so every drill through the atom level filtered to zero rows and
silently reset wheel_root. This locks in the invariant the bug violated — every emitted
sector's click path selects a non-empty slice — exercised with underscore-bearing atoms.
"""
import pandas as pd

from cube import CATEGORY_LEVELS
from views.spending import _drill_filter, _nothing_visible_under, hierarchy_nodes

_ROWS = pd.DataFrame([
    {"tier0": "Discretionary", "tier1": "Dining Out", "tier2": "Coffee",
     "atom": "FOOD_AND_DRINK_COFFEE", "merchant": "Blue Bottle", "spend": 6.5},
    {"tier0": "Discretionary", "tier1": "Dining Out", "tier2": "Coffee",
     "atom": "FOOD_AND_DRINK_COFFEE", "merchant": "Sightglass", "spend": 5.0},
    {"tier0": "Necessary", "tier1": "Groceries", "tier2": "Groceries",
     "atom": "FOOD_AND_DRINK_GROCERIES", "merchant": "Costco", "spend": 343.0},
    {"tier0": "Necessary", "tier1": "Utilities", "tier2": "Telephone",
     "atom": "RENT_AND_UTILITIES_TELEPHONE", "merchant": "T-Mobile", "spend": 70.0},
])


def test_every_sector_click_resolves_to_a_nonempty_slice():
    nodes, paths = hierarchy_nodes(_ROWS, CATEGORY_LEVELS, [])
    assert any(len(p) == len(CATEGORY_LEVELS) for p in paths), "no merchant-depth leaf"
    for node in nodes:
        path = paths[int(node["id"])]
        assert not _drill_filter(_ROWS, path).empty, f"{node} {path} filtered to nothing"


def test_every_parent_is_the_sum_of_its_children():
    nodes, _ = hierarchy_nodes(_ROWS, CATEGORY_LEVELS, [])
    for node in nodes:
        children = [n["value"] for n in nodes if n["parent"] == node["id"]]
        assert not children or abs(sum(children) - node["value"]) < 0.01


def test_atom_sector_labels_are_humanized_even_though_state_is_raw():
    nodes, paths = hierarchy_nodes(_ROWS, CATEGORY_LEVELS, [])
    # the drill state keeps the raw underscore code...
    assert any(p[-1] == "FOOD_AND_DRINK_COFFEE" for p in paths if len(p) == 4)
    # ...while the visible label for that sector is humanized
    labels = [n["label"] for n in nodes]
    assert "Food and drink coffee" in labels
    assert "FOOD_AND_DRINK_COFFEE" not in labels


def test_given_a_focus_when_everything_under_it_is_hidden_or_gone_then_nothing_is_visible():
    rows = pd.DataFrame({CATEGORY_LEVELS[0]: ["a", "a", "b"], "hidden": [True, True, False]})
    assert _nothing_visible_under(rows, ["a"]) and _nothing_visible_under(rows, ["z"])
    assert not _nothing_visible_under(rows, ["b"])
