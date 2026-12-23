"""personal_rules.json: rules apply as written, and a mistake in it is reported instead of
silently switching a rule off."""
import json

import pytest

from src import rules
from src.personal_rules import load_personal_rules

GROCERIES = ["FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"]
NONE: dict[str, list] = {"pos_prefix": [], "website": [], "keyword": []}


@pytest.fixture
def load(tmp_path):
    def _load(content):
        path = tmp_path / "personal_rules.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return load_personal_rules(path)
    return _load


def given_no_file_when_loaded_then_no_overlay_and_no_warning(tmp_path, capsys):
    assert load_personal_rules(tmp_path / "personal_rules.json") == NONE
    assert capsys.readouterr().err == ""


def given_capitalised_keyword_when_loaded_then_it_matches(load, make_record, monkeypatch):
    loaded = load({"keyword": [["Main Street Co-op", GROCERIES, "auto"]]})
    monkeypatch.setattr(rules, "KEYWORD_RULES", loaded["keyword"])

    hit = rules.apply_rules(make_record(name="MAIN STREET CO-OP 12", website=None))

    assert (hit.primary, hit.detailed) == tuple(GROCERIES)


@pytest.mark.parametrize("content", ["{ not json", "null", "[]", "5", '"x"'])
def given_a_file_that_is_not_an_object_when_loaded_then_reported_and_ignored(
        load, content, capsys):
    assert load(content) == NONE
    assert "personal_rules.json" in capsys.readouterr().err


@pytest.mark.parametrize("entry, problem", [
    ("not-a-triple", "expected"),
    ([" ", GROCERIES, "auto"], "empty"),
    (["x", ["FOOD_AND_DRINK", "FOOD_AND_DRINK_SNACKS"], "auto"], "not a valid category"),
    (["x", GROCERIES, "always"], "trust"),
])
def given_a_bad_rule_when_loaded_then_only_it_is_ignored(load, entry, problem, capsys):
    good = ["corner shop", GROCERIES, "flag"]

    loaded = load({"keyword": [entry, good]})

    assert loaded["keyword"] == [("corner shop", tuple(GROCERIES), "flag")]
    err = capsys.readouterr().err
    assert "keyword rule 1" in err and problem in err


def given_a_misspelled_table_when_loaded_then_reported(load, capsys):
    assert load({"keywords": []}) == NONE
    assert "unknown table 'keywords'" in capsys.readouterr().err
