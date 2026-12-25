"""Data problems reported by any step are repeated at the end and kept until seen."""
import json
import os

import pytest

from src import issues


def _kept(root):
    return [issue["text"] for issue in json.loads((root / "logs" / "data_issues.json").read_text())]


def given_reported_issues_when_the_run_ends_then_they_are_repeated_and_kept(tmp_path, capsys):
    with issues.collected(tmp_path):
        issues.add("Sheet July is no longer on Drive.")
        with open(os.environ[issues.ISSUES_ENV], "a") as handle:
            handle.write(json.dumps({"text": "2 conflicts to settle", "on_page": True}) + "\n")

    said = capsys.readouterr().out
    assert "data issues (2)" in said and "2 conflicts to settle" in said
    assert _kept(tmp_path) == ["Sheet July is no longer on Drive."]
    assert issues.ISSUES_ENV not in os.environ
    assert (tmp_path / "logs" / "data_issues.json").stat().st_mode & 0o777 == 0o600


def given_an_issue_not_yet_seen_when_a_later_run_is_clean_then_it_stays(tmp_path):
    for texts in (["Sheet July is gone."], [], ["Sheet July is gone.", "The archive is empty."]):
        with issues.collected(tmp_path):
            for text in texts:
                issues.add(text)
    assert _kept(tmp_path) == ["Sheet July is gone.", "The archive is empty."]


def given_a_run_cut_short_when_it_exits_then_its_issues_are_still_kept(tmp_path):
    with pytest.raises(SystemExit), issues.collected(tmp_path):
        issues.add("convert: converter exited 1.")
        raise SystemExit("stopped")
    assert _kept(tmp_path) == ["convert: converter exited 1."]


def given_a_damaged_list_when_a_run_adds_to_it_then_the_damage_is_said(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "data_issues.json").write_text("[{")
    with issues.collected(tmp_path):
        issues.add("new")
    assert len(_kept(tmp_path)) == 2 and "was damaged" in _kept(tmp_path)[0]
