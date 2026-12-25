"""The Data issues page: a conflict is settled by one press, and nothing is dropped unseen."""
import json

import pytest

import sheet_conflicts
from tests.ui._harness import widget
from views import data_issues_view


@pytest.fixture
def root(cube_df):
    return data_issues_view.ROOT


@pytest.fixture
def conflict(root, cube_df):
    txn = str(cube_df["transaction_id"].iloc[0])
    raised = {"kind": "cross_sheet", "field": "note", "row_id": txn, "id": "c1", "raised_at": "2026-07-01",
              "txns": [txn], "app": None, "deleted": ["f1"],
              "row": {"date": "07/06/2026", "amount": "$10.00", "description": "**Market**"},
              "values": [{"file_id": "f1", "title": "July", "row_id": txn, "value": "cash"},
                         {"file_id": "f2", "title": "July copy", "row_id": txn, "value": "card"}]}
    path = root / "sheet_sync" / "conflicts.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(raised) + "\n")
    return raised


def test_given_no_files_then_the_page_says_so(boot_app):
    assert "No data issues." in [info.value for info in boot_app("Data issues").info]


def test_given_a_conflict_when_a_value_is_chosen_then_it_is_saved_and_leaves_the_page(
        boot_app, isolate_writes, root, conflict):
    at = boot_app("Data issues")
    labels = [button.label for button in at.button if (button.key or "").startswith("di_c1")]
    assert labels == ["Leave the app without a note", "Use cash, from July (deleted)", "Use card, from July copy"]

    widget(at.button, key="di_c1_1").click()
    at.run()

    assert not at.exception
    (edit,) = [json.loads(line) for line in isolate_writes.read_text().splitlines()]
    assert edit["note"] == "cash" and edit["match"] == {"transaction_id": conflict["txns"][0]}
    assert sheet_conflicts.unsettled(root) == []
    assert "No data issues." in [info.value for info in at.info]


def test_given_an_issue_when_marked_as_seen_then_it_is_gone_and_overview_stops_pointing_to_it(
        boot_app, root):
    (root / "logs").mkdir(parents=True)
    (root / "logs" / "data_issues.json").write_text(
        json.dumps([{"at": "2026-07-01T08:00:00", "text": "Sheet July is gone."}]))
    at = boot_app("Data issues")
    assert ["Sheet July is gone. (2026-07-01)"] == [w.value.replace("\\", "") for w in at.warning]

    widget(at.button, key="di_seen").click()
    at.run()

    assert data_issues_view.count() == 0


def test_given_a_damaged_conflict_file_then_the_page_says_so(boot_app, root):
    (root / "sheet_sync").mkdir(parents=True)
    (root / "sheet_sync" / "conflicts.jsonl").write_text('{"id": ')
    assert data_issues_view.count() == 1
    assert "line 1 is unreadable" in boot_app("Data issues").error[0].value


def test_given_a_damaged_file_the_app_reads_then_the_page_names_it(boot_app, root):
    (root / "sheet_exports").mkdir(parents=True)
    (root / "sheet_exports" / "manifest.jsonl").write_text('{}\n{"title": \n')
    assert data_issues_view.count() == 1
    (error,) = boot_app("Data issues").error
    assert "manifest.jsonl" in error.value.replace("\\", "") and "line 2" in error.value
