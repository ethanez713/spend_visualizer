"""Merge, reject and revoke on the real archive; the intent log is redirected to tmp."""
import json

import pytest

from tests.ui._harness import data, go, press, rows, send, widget


def _count(at) -> int:
    label = next((b.label for b in at.button if b.key == "open_duplicates"), "0")
    return int(label.rsplit(" ", 1)[-1])


def _merchant_count(at) -> int:
    return len(data(at, "merchant_pick")["rows"])


def _lines(log) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()]


@pytest.fixture
def merchants(boot_app):
    at = boot_app("Merchants")
    if not _count(at):
        pytest.skip("no merge candidates in the archive")
    return at


def test_given_a_candidate_when_merged_then_one_merchant_fewer_and_revoke_restores_it(
        merchants, isolate_writes):
    at, before, candidates = merchants, _merchant_count(merchants), _count(merchants)
    press(at, "open_duplicates")

    send(at, "duplicates", type="act", id=next(iter(rows(at, "duplicates"))), act="merge")

    written = _lines(isolate_writes)
    assert len(written) == 1 and written[0]["action"] == "merchant_alias"
    assert _merchant_count(at) == before - 1 and _count(at) < candidates

    go(at, "Overrides")
    send(at, "ov_merge_rows", type="act", id=written[0]["id"], act="revoke")
    go(at, "Merchants")

    assert _merchant_count(at) == before and _count(at) == candidates


def test_given_a_candidate_when_rejected_then_it_is_not_suggested_again(merchants, isolate_writes):
    at, candidates = merchants, _count(merchants)
    press(at, "open_duplicates")
    pair = next(iter(rows(at, "duplicates")))

    send(at, "duplicates", type="act", id=pair, act="distinct")

    assert "distinct" in _lines(isolate_writes)[0]["set"]
    assert _count(at) == candidates - 1


def test_given_a_merchant_when_opened_then_any_other_can_be_merged_by_hand(
        boot_app, isolate_writes, cube_df):
    at = boot_app("Merchants")
    before = _merchant_count(at)
    press(at, "open_merge")

    pick = widget(at.selectbox, key_prefix="mm_pick_")
    shown = pick.key.removeprefix("mm_pick_")
    spending = cube_df[(cube_df["flow"] == "spend") & ~cube_df["merchant_id"].isin(["", "unknown", shown])]
    pick.set_value(spending["merchant_id"].iloc[0]).run()
    press(at, f"mm_manual_{shown}")

    assert "into" in _lines(isolate_writes)[0]["set"]
    assert _merchant_count(at) < before


def test_given_two_subscriptions_under_one_name_when_merchants_opens_then_both_are_listed(
        boot_app, cube_df):
    recurring = cube_df[(cube_df["recurrence"] == "recurring") & (cube_df["flow"] == "spend")]
    ids = recurring.groupby("merchant")["merchant_id"].nunique()
    if ids.empty or ids.max() < 2:
        pytest.skip("no two recurring merchants share a name in the archive")

    at = boot_app("Merchants")

    names = [r["name"] for r in data(at, "recurring_pick")["rows"]]
    assert names.count(ids.idxmax()) == ids.max()


def test_given_an_earlier_period_when_merchants_opens_then_subscriptions_are_not_overdue(boot_app):
    at = boot_app("Merchants")
    now = data(at, "recurring_pick")["rows"]
    widget(at.radio, key="f_period").set_value("Last month").run()
    assert not at.exception and data(at, "recurring_pick")["rows"] == now
