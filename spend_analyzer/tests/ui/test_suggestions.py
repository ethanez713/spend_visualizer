"""The Suggestions page: each decision is one intent, and the row leaves the queue at once.

Runs over the archive's real pending suggestions (skips when there are none); the
intent log is redirected to tmp by conftest.
"""
import json
import re

import pytest

from tests.ui._harness import data, rows, send, shown, texts, value


def _queue(at) -> list[str]:
    return list(rows(at, "suggestions_table")) if shown(at, "suggestions_table") else []


def _only_intent(log) -> dict:
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1, lines
    return json.loads(lines[0])


@pytest.fixture
def review(boot_app, cube_df):
    if not cube_df["review_pending"].fillna(False).any():
        pytest.skip("no pending suggestions in the archive")
    return boot_app("Suggestions")


def test_given_pending_row_when_kept_then_suggestion_is_dismissed_and_row_leaves(
        review, cube_df, isolate_writes):
    before = _queue(review)
    tid = before[0]
    row = cube_df[cube_df["transaction_id"] == tid].iloc[0]
    send(review, "suggestions_table", type="act", id=tid, act="keep")

    it = _only_intent(isolate_writes)
    assert (it["action"], it["source"]) == ("dismiss", "ui-review")
    assert it["match"] == {"transaction_id": tid}
    assert (it["dismissed"]["primary"], it["dismissed"]["detailed"]) == (
        row["review_primary"], row["review_detailed"])
    assert before[0] not in _queue(review) and len(_queue(review)) == len(before) - 1


def test_given_pending_row_when_accepted_then_suggestion_becomes_the_category(
        review, cube_df, isolate_writes):
    tid = _queue(review)[0]
    row = cube_df[cube_df["transaction_id"] == tid].iloc[0]
    send(review, "suggestions_table", type="act", id=tid, act="one")

    it = _only_intent(isolate_writes)
    assert (it["set"]["primary"], it["set"]["detailed"]) == (
        row["review_primary"], row["review_detailed"])
    assert it["scope"] == "transaction" and tid not in _queue(review)


def test_given_a_suggestion_with_a_merchant_when_accepted_for_the_shop_then_the_rule_covers_it(
        review, isolate_writes):
    whole = next((i for i, row in rows(review, "suggestions_table").items() if not row["x"][1].get("off")), None)
    if whole is None:
        pytest.skip("no suggestion on a charge the bank names a shop for")

    send(review, "suggestions_table", type="act", id=whole, act="all")

    assert _only_intent(isolate_writes)["scope"] == "merchant"


SCREAMING = re.compile(r"[A-Z]{3,}_[A-Z]")


def _rendered_text(at, table: str) -> str:
    cells = [value(cell) for row in data(at, table)["rows"] for name, cell in row["c"].items() if name != "x"]
    return "\n".join([*texts(at), *cells])


def test_given_suggestions_when_shown_then_no_raw_category_codes(review):
    assert not SCREAMING.search(_rendered_text(review, "suggestions_table"))


def test_given_an_override_when_listed_then_no_raw_category_codes(boot_app, cube_df, isolate_writes):
    import manual_edits
    raw = next(iter(manual_edits.raw_index().values()))
    manual_edits.add_edit(raw, scope="transaction", primary="TRANSFER_IN",
                          detailed="TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS")

    at = boot_app("Overrides")

    assert "Transfer in / investment and retirement funds" in _rendered_text(at, "ov_category_rows")
    assert not SCREAMING.search(_rendered_text(at, "ov_category_rows"))
