"""The Review view over the real archive with an empty (tmp) intent log: the Sheet baseline,
signing off a shop or one budget line, and undoing it. Every write lands in the tmp log."""
import json

import pytest

import signoff
from budget_model import load_budget_model
from tests.ui._harness import data, press, rows, send, value, widget


@pytest.fixture
def app_df(cube_df, isolate_writes):
    """The frame the app builds over the tmp intent log (``cube_df`` replays the live one,
    whose overrides move a few rows between categories)."""
    from data import build_cube
    return build_cube().df


def _signoffs(log):
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [json.loads(line) for line in lines if json.loads(line).get("action") == "budget_review"]


def test_given_no_signoffs_when_baseline_pressed_then_one_signoff_of_the_sheet_rows(
        boot_app, isolate_writes, app_df):
    expected = signoff.baseline(app_df, signoff.manifest_path(), load_budget_model().needs_decision)
    if not expected:
        pytest.skip("no Sheet export manifest in the data root")
    at = boot_app("Review")

    widget(at.button, key="so_baseline").click()
    at.run()

    written = _signoffs(isolate_writes)
    assert not at.exception and len(written) == 1
    assert written[0]["set"]["reviewed"] == expected


SIGN_DINING = "so_Dining Out_sign"


def _open_dining(boot_app):
    at = boot_app("Review")
    widget(at.segmented_control, key="so_mode").set_value("Every charge").run()
    return send(at, "so_group_pick", type="pick", id="Dining Out")


def _is_dining_check(key) -> bool:
    return (key or "").startswith("so_Dining Out_") and key.endswith("_checked")


def _sign_off_dining(at) -> None:
    checked = [c for c in at.checkbox if _is_dining_check(c.key)]
    if checked:
        checked[0].set_value(True).run()
    widget(at.button, key=SIGN_DINING).click()
    at.run()


def test_given_more_rows_than_the_grid_shows_when_signing_then_a_confirm_enables_the_button(
        boot_app, isolate_writes, app_df):
    if (app_df["budget_cat"] == "Dining Out").sum() <= 20:
        pytest.skip("no group larger than the grid in the archive")
    at = _open_dining(boot_app)

    sign = widget(at.button, key=SIGN_DINING)
    assert sign.disabled

    next(c for c in at.checkbox if _is_dining_check(c.key)).set_value(True).run()
    assert not widget(at.button, key=SIGN_DINING).disabled


def test_given_a_category_group_when_signed_off_then_one_signoff_of_exactly_its_rows(
        boot_app, isolate_writes, app_df):
    dining = set(app_df.loc[app_df["budget_cat"] == "Dining Out", "transaction_id"])
    if not dining:
        pytest.skip("no Dining Out rows in the archive")
    at = _open_dining(boot_app)

    _sign_off_dining(at)

    written = _signoffs(isolate_writes)
    assert not at.exception and len(written) == 1
    assert set(written[0]["set"]["reviewed"]) == dining
    assert set(written[0]["set"]["reviewed"].values()) == {"Dining Out"}
    assert "Dining Out" not in rows(at, "so_group_pick")


def test_given_a_signoff_when_undone_then_revoked_and_the_group_returns(
        boot_app, isolate_writes, app_df):
    if not (app_df["budget_cat"] == "Dining Out").any():
        pytest.skip("no Dining Out rows in the archive")
    at = _open_dining(boot_app)
    _sign_off_dining(at)
    sign_id = _signoffs(isolate_writes)[0]["id"]

    send(at, "so_recent_table", type="act", id=sign_id, act="undo")

    entries = [json.loads(line) for line in isolate_writes.read_text().splitlines()]
    assert not at.exception
    assert {"action": "revoke", "revokes": sign_id}.items() <= entries[-1].items()
    assert "Dining Out" in rows(at, "so_group_pick")


def _named_merchant_row(app_df):
    import manual_edits
    raw = manual_edits.raw_index()
    spend = app_df[(app_df["flow"] == "spend") & app_df["merchant"].notna()]
    named = [t for t in spend["transaction_id"] if (raw.get(t) or {}).get("merchant_entity_id")]
    if not named:
        pytest.skip("no row with a Plaid merchant entity in the archive")
    return raw[named[0]]


def _intents(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_given_a_merchant_offer_when_accepted_then_a_merchant_budget_rule_is_written(
        boot_app, isolate_writes, app_df):
    record = _named_merchant_row(app_df)
    at = boot_app("Review")
    at.session_state["so_offers"] = {"Some merchant": {
        "transaction_id": record["transaction_id"], "merchant": "Some merchant", "category": "Travel"}}
    at.run()

    send(at, "so_offers_table", type="act", id="Some merchant", act="yes")

    written = _intents(isolate_writes)
    assert not at.exception and len(written) == 1
    assert written[0]["action"] == "budget_edit" and written[0]["scope"] == "merchant"
    assert written[0]["set"] == {"budget_category": "Travel"}
    assert written[0]["match"]["merchant_entity_id"] == record["merchant_entity_id"]


def test_given_own_merchant_rule_in_the_batch_when_changed_then_revoked_and_replaced(
        boot_app, isolate_writes, app_df):
    import budget_edits
    record = _named_merchant_row(app_df)
    rule = budget_edits.build_edit(record, scope="merchant", category="Travel")
    budget_edits.append_edits([rule], str(isolate_writes))
    at = boot_app("Review")

    send(at, "so_own_rules", type="edit", id=rule["id"], col="line", value="Groceries")
    press(at, "so_rule_change")

    written = _intents(isolate_writes)[1:]
    assert not at.exception
    assert [e["action"] for e in written] == ["budget_edit", "revoke"]
    assert written[0]["match"] == rule["match"] and written[0]["set"] == {"budget_category": "Groceries"}
    assert written[1]["revokes"] == rule["id"]


def _accept(at, **over):
    pad = data(at, "so_pad")
    return send(at, "so_pad", **{"type": "accept", "shop": pad["shop"], "choice": pad["now"], "same": True, "sign": True, **over})


def test_given_a_shop_when_accepted_as_it_is_then_only_a_signoff_of_its_rows_is_written(boot_app, isolate_writes):
    at = boot_app("Review")
    shop, ids = data(at, "so_pad")["shop"], set(rows(at, "so_rows"))

    _accept(at)

    (entry,) = _intents(isolate_writes)
    assert entry["action"] == "budget_review" and set(entry["set"]["reviewed"]) == ids
    assert shop not in rows(at, "so_shop_pick") and data(at, "so_pad")["shop"] != shop


def test_given_a_shop_moved_to_another_line_when_undone_then_every_intent_of_it_is_revoked(boot_app, isolate_writes):
    at = boot_app("Review")
    pad = data(at, "so_pad")
    other = next(c for c in pad["choices"] if c not in (pad["now"], pad["out"]))

    _accept(at, choice=other)
    written = _intents(isolate_writes)
    assert {e["action"] for e in written} == {"budget_edit", "budget_review"}
    assert all(c == other for c in written[-1]["set"]["reviewed"].values())
    if pad["rules"]:
        assert "merchant" in {e.get("scope") for e in written}

    send(at, "so_pad", type="undo")
    revoked = {e["revokes"] for e in _intents(isolate_writes) if e["action"] == "revoke"}
    assert revoked == {e["id"] for e in written}
    assert pad["shop"] in rows(at, "so_shop_pick")


def test_given_one_charge_set_by_itself_when_the_shop_is_accepted_then_it_keeps_its_line(boot_app, isolate_writes):
    at = boot_app("Review")
    if len(rows(at, "so_rows")) < 2:
        pytest.skip("the busiest shop has one charge")
    one, pad = next(iter(rows(at, "so_rows"))), data(at, "so_pad")
    send(at, "so_rows", type="edit", id=one, col="category", value=signoff.NOT_IN_BUDGET)
    send(at, "so_rows", type="edit", id=one, col="note", value="a gift")
    assert not isolate_writes.exists(), "an edit in the grid is written only on accept"

    _accept(at)

    written = _intents(isolate_writes)
    (edit,) = [e for e in written if e["action"] == "budget_edit"]
    assert edit["scope"] == "transaction" and edit["set"] == {"exclude": True} and edit["note"] == "a gift"
    reviewed = written[-1]["set"]["reviewed"]
    assert reviewed.pop(one) is None and set(reviewed.values()) <= {pad["now"]}


def test_given_unticked_charges_when_the_shop_is_accepted_then_they_stay_in_review(boot_app, isolate_writes):
    at = boot_app("Review")
    shop, ids = data(at, "so_pad")["shop"], list(rows(at, "so_rows"))
    if len(ids) < 2:
        pytest.skip("the busiest shop has one charge")
    send(at, "so_rows", type="check", ids=ids[1:], seq=data(at, "so_rows")["seq"] + 1)

    _accept(at)

    (entry,) = _intents(isolate_writes)
    assert set(entry["set"]["reviewed"]) == set(ids[1:])
    assert value(rows(at, "so_shop_pick")[shop]["count"]) == "1"


def test_given_a_stale_press_when_it_names_another_shop_then_nothing_is_written(boot_app, isolate_writes):
    at = boot_app("Review")
    _accept(at, shop="not the shop shown")
    assert not isolate_writes.exists()
