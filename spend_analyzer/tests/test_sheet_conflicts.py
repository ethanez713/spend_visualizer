"""Conflicts from the Sheet sync: raised with what a person needs, settled once, never lost."""
import json

import pytest

import budget_edits
import sheet_conflicts
from sheet_merge.model import EXCLUDED
from tests.test_sheet_sync import (_added, _category_edit, _edit, _ledger, _manifest, _root, _row)
from tools import sheet_sync as tool

GOALS = ["Groceries", "Dining Out", "Travel", "Gifts"]
BOTH = [_manifest(file_id="f1"), _manifest(file_id="f2", title="July copy")]
DISAGREE = [_category_edit(), _category_edit("Travel", file_id="f2", title="July copy")]
RECORDS = {f"t{i}": {"transaction_id": f"t{i}", "pending": False, "name": "Market",
                     "merchant_name": "Market"} for i in range(1, 9)}


@pytest.fixture
def issues(tmp_path, monkeypatch):
    path = tmp_path / "issues.jsonl"
    monkeypatch.setenv("SPEND_DATA_ISSUES", str(path))

    def said():
        lines = path.read_text().splitlines() if path.is_file() else []
        path.unlink(missing_ok=True)
        return " | ".join(json.loads(line)["text"] for line in lines)
    return said


def _log(root):
    return root / "plaid_category_transformer" / "data" / "manual_edits.jsonl"


def _categories(root):
    lines = _log(root).read_text().splitlines() if _log(root).is_file() else []
    return [json.loads(line).get("set", {}) for line in lines]


def _drive_lists(root, *file_ids):
    (root / "sheet_edits" / "drive_sheets.json").write_text(json.dumps(file_ids))


def _sync(root, code=0):
    assert tool.main(["--data-root", str(root), "--accept-backfill"]) == code


def _settle(root, conflict, value):
    sheet_conflicts.settle(root, conflict, value, RECORDS, str(_log(root)))


def _app_says_travel(root):
    budget_edits.append_edits([budget_edits.build_edit(RECORDS["t1"], scope="transaction",
                                                       category="Travel")], str(_log(root)))


def _files(root):
    return {path: path.read_bytes() for path in root.rglob("*")
            if path.is_file() and path.name != "issues.jsonl"}


@pytest.fixture
def disputed(tmp_path, issues):
    """Two Sheets gave one transaction different categories, and the first Sheet is deleted."""
    root = _root(tmp_path, DISAGREE, BOTH, GOALS)
    _drive_lists(root, "f2")
    _sync(root)
    return root


def test_a_conflict_with_a_deleted_sheet_is_said_out_loud_and_names_the_sheet(disputed, issues):
    assert "1 conflict between the Sheets and the app to settle" in issues()
    (conflict,) = sheet_conflicts.unsettled(disputed)
    assert conflict["txns"] == ["t1"] and conflict["app"] is None
    assert conflict["row"] == {"date": "07/06/2026", "amount": "$10.00", "description": "Market"}
    assert sheet_conflicts.choices(conflict, GOALS) == [
        (None, "Leave the app as it is"),
        ("Dining Out", "Use Dining Out, from July (deleted)"),
        ("Travel", "Use Travel, from July copy")]


def test_an_unsettled_conflict_is_raised_every_run_under_one_id(disputed, issues):
    (first,) = sheet_conflicts.unsettled(disputed)
    issues()
    _sync(disputed)
    assert "1 conflict" in issues()
    assert sheet_conflicts.unsettled(disputed) == [first]


@pytest.mark.parametrize("value, app, sent", [
    ("Dining Out", [{"budget_category": "Dining Out"}], ["Dining Out"]),
    ("Travel", [{"budget_category": "Travel"}], []),
    (None, [], []),
])
def test_a_settled_conflict_is_carried_out_and_not_raised_again(disputed, issues, value, app, sent):
    (conflict,) = sheet_conflicts.unsettled(disputed)
    _settle(disputed, conflict, value)
    assert sheet_conflicts.unsettled(disputed) == []

    issues()
    for _ in range(2):
        _sync(disputed)
        outbox = sheet_conflicts.read_jsonl(disputed / "sheet_sync" / "outbox.jsonl")
        assert [(line["file_id"], line["value"]) for line in outbox] == [("f2", v) for v in sent]
        assert _categories(disputed) == app and "conflict" not in issues()

    (kept,) = sheet_conflicts.read_jsonl(disputed / "sheet_sync" / "settled.jsonl")
    assert {v["value"] for v in kept["conflict"]["values"]} == {"Dining Out", "Travel"}


def test_a_sheet_changed_after_the_decision_is_weighed_again(disputed):
    (conflict,) = sheet_conflicts.unsettled(disputed)
    _settle(disputed, conflict, "Dining Out")
    later = [DISAGREE[0], _category_edit("Gifts", file_id="f2", title="July copy")]
    (disputed / "sheet_edits" / "edits.jsonl").write_text(
        "".join(json.dumps(edit) + "\n" for edit in later))

    _sync(disputed)

    (raised,) = sheet_conflicts.unsettled(disputed)
    assert raised["id"] != conflict["id"] and (raised["sheet"], raised["app"]) == ("Gifts", "Dining Out")


def test_the_same_disagreement_coming_back_is_a_new_question(tmp_path, issues):
    root = _root(tmp_path, [_category_edit()], [_manifest()], GOALS)
    _drive_lists(root, "f1")
    _app_says_travel(root)
    _sync(root)
    (first,) = sheet_conflicts.unsettled(root)
    _settle(root, first, None)
    _sync(root)
    assert sheet_conflicts.unsettled(root) == []

    base = root / "sheet_sync" / "base.jsonl"
    base.write_text(json.dumps({"file_id": "f1", "row_id": "t1", "field": "category",
                                "value": "Groceries"}) + "\n")
    _sync(root)

    (again,) = sheet_conflicts.unsettled(root)
    assert (again["sheet"], again["app"]) == (first["sheet"], first["app"]) and again["id"] != first["id"]


def test_keeping_the_apps_category_for_a_row_deleted_from_its_sheet_lasts(tmp_path, issues):
    root = _root(tmp_path, [_edit(_ledger(), None, ["row_deleted"])], [_manifest()], GOALS)
    _drive_lists(root, "f1")
    _app_says_travel(root)
    _sync(root)
    (conflict,) = sheet_conflicts.unsettled(root)
    assert [label for _, label in sheet_conflicts.choices(conflict, GOALS)] == [
        "Keep the app's: Travel", "Not in the budget, from July"]
    _settle(root, conflict, None)
    for _ in range(2):
        _sync(root)
        assert sheet_conflicts.unsettled(root) == []
    assert _categories(root) == [{"budget_category": "Travel"}]


@pytest.fixture
def emptied(tmp_path, issues):
    """Every row of a six-row Sheet was deleted at once."""
    rows = [_row(f"t{i}", Description=f"Shop {i}") for i in range(1, 7)]
    edits = [_edit(row["ledger"], None, ["row_deleted"], txn=row["transaction_id"]) for row in rows]
    root = _root(tmp_path, edits, [_manifest(rows=rows)], GOALS, rows=list(RECORDS.values()))
    _drive_lists(root, "f1")
    _sync(root)
    return root


@pytest.mark.parametrize("value, excluded", [(EXCLUDED, 6), (None, 0)])
def test_an_emptied_sheet_changes_nothing_until_confirmed(emptied, value, excluded):
    assert _categories(emptied) == []
    (conflict,) = sheet_conflicts.unsettled(emptied)
    assert conflict["kind"] == "mass_deletion" and len(conflict["txns"]) == 6

    _settle(emptied, conflict, value)
    for _ in range(2):
        _sync(emptied)
        assert sheet_conflicts.unsettled(emptied) == []
        assert _categories(emptied) == [{"exclude": True}] * excluded


@pytest.mark.parametrize("value, imported", [("Travel", ["Travel"]), (None, [])])
def test_a_hand_typed_row_with_an_unknown_category_can_be_settled(tmp_path, issues, value, imported):
    root = _root(tmp_path, [_added(Category="Spaceships")], [_manifest()], GOALS)
    _drive_lists(root, "f1")
    _sync(root)
    (conflict,) = sheet_conflicts.unsettled(root)
    assert conflict["row"]["description"] == "Farmers market"

    _settle(root, conflict, value)
    for _ in range(2):
        _sync(root)
        assert sheet_conflicts.unsettled(root) == []
        assert [chosen["budget_category"] for chosen in _categories(root)] == imported


def _cut(path):
    path.write_text(path.read_text()[:-20])


def _remove(path):
    path.unlink()


@pytest.mark.parametrize("damage, name", [
    (_cut, "sheet_edits/edits.jsonl"),
    (_cut, "sheet_exports/manifest.jsonl"),
    (_cut, "sheet_sync/base.jsonl"),
    (_cut, "plaid_category_transformer/data/manual_edits.jsonl"),
    (_remove, "sheet_edits/edits.jsonl"),
    (_remove, "sheet_exports/manifest.jsonl"),
    (_remove, "plaid_category_transformer/data/manual_edits.jsonl"),
])
def test_a_damaged_or_missing_file_stops_the_sync_before_it_writes(tmp_path, issues, damage, name):
    root = _root(tmp_path, [_category_edit()], [_manifest()], GOALS)
    _drive_lists(root, "f1")
    _sync(root)
    issues()
    damage(root / name)
    before = _files(root)

    _sync(root, code=1)

    said = issues()
    assert "stopped and changed nothing" in said and name in said
    assert _files(root) == before


def test_losing_the_agreed_values_or_the_drive_listing_is_said(tmp_path, issues):
    root = _root(tmp_path, [_category_edit()], [_manifest()], GOALS)
    _sync(root)
    assert "drive_sheets.json is missing" in issues()

    (root / "sheet_sync" / "base.jsonl").unlink()
    before = _files(root)
    assert tool.main(["--data-root", str(root)]) == 0
    assert "base.jsonl is missing" in issues() and _files(root) == before


def test_edits_that_cannot_be_carried_over_are_listed_with_the_reason(tmp_path, issues, capsys):
    unmatched = _edit(_ledger(Description="Mystery"), _ledger(Description="Mystery", Category="Travel"),
                      ["category_change"], matched=False)
    root = _root(tmp_path, [unmatched], [_manifest()], GOALS)
    _drive_lists(root, "f1")
    _sync(root)

    assert "1 Sheet edit could not be carried over" in issues()
    assert "Mystery  not carried over  no bank transaction matches this row" in capsys.readouterr().out
    (problem,) = sheet_conflicts.problems(root)
    assert problem["description"] == "Mystery"


def test_waiting_for_the_first_review_is_said(tmp_path, issues):
    root = _root(tmp_path, [_category_edit()], [_manifest()], GOALS)
    assert tool.main(["--data-root", str(root)]) == 0
    assert "the first import waits for your review" in issues()
