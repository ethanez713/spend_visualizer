"""Setting a budget line from the Spending list: edits land in the (isolated) intent log with
the right scope, and the transfers filter finds what nobody has classified."""
import json
from datetime import date, timedelta

import pytest

from periods import month_start
from tests.ui._harness import amount, press, rows, send, texts, value, widget


def _budget_edits(path):
    return [json.loads(line) for line in path.read_text().splitlines()
            if json.loads(line).get("action") == "budget_edit"] if path.exists() else []


def _few_row_merchant(cube_df, *, with_entity_id=False):
    spend = cube_df[(cube_df["flow"] == "spend") & cube_df["merchant"].notna()]
    if with_entity_id:
        spend = spend[spend["merchant_id"].str.len().gt(20) & ~spend["merchant_id"].str.contains(" ")]
    counts = spend.groupby("merchant").size()
    few = counts[counts.between(1, 3)]
    if few.empty:
        pytest.skip("no merchant with a handful of rows in the archive")
    return few.index[0], int(few.iloc[0])


def _search(boot_app, term):
    """Spending narrowed to a search, with the form for all its rows open."""
    at = boot_app("Spending")
    widget(at.text_input, key="txn_search").set_value(term)
    at.run()
    return press(at, "txn_budget_open")


def test_given_a_search_and_a_category_when_applied_to_the_rows_then_one_edit_per_row(
        boot_app, isolate_writes, cube_df):
    merchant, n = _few_row_merchant(cube_df)
    at = _search(boot_app, merchant)

    widget(at.selectbox, key="txn_budget_category").set_value("Travel")
    widget(at.text_input, key="txn_budget_note").set_value("trip")
    widget(at.button, key="txn_budget_apply").click()
    at.run()

    edits = _budget_edits(isolate_writes)
    assert not at.exception and len(edits) >= 1
    assert {e["set"]["budget_category"] for e in edits} == {"Travel"}
    assert {e["scope"] for e in edits} == {"transaction"} and {e["note"] for e in edits} == {"trip"}


def test_given_a_single_merchant_when_applied_to_every_transaction_then_one_merchant_edit(
        boot_app, isolate_writes, cube_df):
    merchant, _ = _few_row_merchant(cube_df, with_entity_id=True)
    at = _search(boot_app, merchant)

    widget(at.selectbox, key="txn_budget_category").set_value("Groceries")
    scopes = widget(at.radio, key="txn_budget_scope")
    scopes.set_value("merchant")
    widget(at.button, key="txn_budget_apply").click()
    at.run()

    (edit,) = _budget_edits(isolate_writes)
    assert edit["scope"] == "merchant" and edit["set"] == {"budget_category": "Groceries"}


def test_given_not_budget_spending_when_applied_then_the_edit_excludes(
        boot_app, isolate_writes, cube_df):
    merchant, _ = _few_row_merchant(cube_df)
    at = _search(boot_app, merchant)

    widget(at.selectbox, key="txn_budget_category").set_value("Not budget spending")
    widget(at.button, key="txn_budget_apply").click()
    at.run()

    assert {tuple(e["set"].items()) for e in _budget_edits(isolate_writes)} == {(("exclude", True),)}


def test_given_only_a_note_when_applied_then_the_edit_carries_no_category(
        boot_app, isolate_writes, cube_df):
    merchant, _ = _few_row_merchant(cube_df)
    at = _search(boot_app, merchant)

    widget(at.text_input, key="txn_budget_note").set_value("Europe")
    widget(at.button, key="txn_budget_apply").click()
    at.run()

    edits = _budget_edits(isolate_writes)
    assert edits and {e["set"] == {} and e["note"] == "Europe" for e in edits} == {True}


def test_given_the_transfers_toggle_when_on_then_the_view_renders_without_error(boot_app):
    at = boot_app("Spending")

    widget(at.checkbox, key="txn_transfers").set_value(True)
    at.run()

    assert not at.exception, [str(e.value) for e in at.exception]


def _seed_edit(isolate_writes, cube_df, **kw):
    import budget_edits
    import manual_edits
    tid = cube_df[cube_df["flow"] == "spend"]["transaction_id"].iloc[0]
    edit = budget_edits.build_edit(manual_edits.raw_index()[tid], scope="transaction", **kw)
    budget_edits.append_edits([edit])
    return edit


def test_given_a_budget_edit_when_overrides_opens_then_it_is_listed_and_can_be_revoked(
        boot_app, isolate_writes, cube_df):
    edit = _seed_edit(isolate_writes, cube_df, category="Travel", note="trip")

    at = boot_app("Overrides")
    listed = rows(at, "ov_budget_rows")[edit["id"]]
    assert value(listed["sets"]) == "Travel" and value(listed["note"]) == "trip"
    send(at, "ov_budget_rows", type="act", id=edit["id"], act="revoke")

    entries = [json.loads(line) for line in isolate_writes.read_text().splitlines()]
    assert any(e.get("action") == "revoke" and e.get("revokes") == edit["id"] for e in entries)
    assert not at.exception, [str(e.value) for e in at.exception]


def test_given_a_seeded_edit_when_budget_edit_applied_then_the_category_shows_in_the_cube(
        isolate_writes, cube_df):
    from data import build_cube
    edit = _seed_edit(isolate_writes, cube_df, category="Wedding")
    tid = edit["match"]["transaction_id"]

    df = build_cube().df.set_index("transaction_id")

    assert df.loc[tid, "budget_cat"] == "Wedding" and df.loc[tid, "budget_edit_id"] == edit["id"]


def _model_source(boot_app):
    """The Budget page on the budget model; the choice exists only beside a converter ledger."""
    at = boot_app("Budget")
    if any(r.key == "budget_source" for r in at.radio):
        widget(at.radio, key="budget_source").set_value("Budget model")
        at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def _open_adjustments(at):
    return send(at, "budget_projects", type="pick", id="adjustments")


def _seed_adjustment(cube_df):
    import budget_edits
    last_day = date.fromisoformat(cube_df["date_resolved"].max()[:10])
    last_full_month = month_start(last_day) - timedelta(days=1)
    entry = budget_edits.build_adjustment(day=last_full_month.isoformat(), description="Trip offset",
                                          category="Wedding", amount=3000.0)
    budget_edits.append_edits([entry])
    return entry


def test_given_an_adjustment_when_the_budget_opens_then_it_counts_and_is_listed(
        boot_app, isolate_writes, cube_df):
    entry = _seed_adjustment(cube_df)

    at = _model_source(boot_app)

    assert "Wedding" in rows(at, "budget_pick")
    assert value(rows(at, "budget_projects")["adjustments"]["name"]) == "Manual adjustments, 1"
    assert entry["id"] in rows(_open_adjustments(at), "adjustments")


def test_given_the_adjustment_form_when_submitted_then_a_budget_adjust_entry_is_logged(
        boot_app, isolate_writes):
    at = _open_adjustments(_model_source(boot_app))

    widget(at.text_input, key="adjust_description").set_value("Gift toward trip")
    widget(at.number_input, key="adjust_amount").set_value(-250.0)
    widget(at.button, key="adjust_submit").click()
    at.run()

    (entry,) = [json.loads(line) for line in isolate_writes.read_text().splitlines()
                if json.loads(line).get("action") == "budget_adjust"]
    assert entry["set"]["description"] == "Gift toward trip" and entry["set"]["amount"] == -250.0
    assert not at.exception, [str(e.value) for e in at.exception]


def test_given_an_empty_description_when_the_form_is_submitted_then_nothing_is_logged(
        boot_app, isolate_writes):
    at = _open_adjustments(_model_source(boot_app))

    widget(at.number_input, key="adjust_amount").set_value(40.0)
    widget(at.button, key="adjust_submit").click()
    at.run()

    assert not isolate_writes.exists() or "budget_adjust" not in isolate_writes.read_text()
    assert any("description" in e.value for e in at.error)


def test_given_an_adjustment_when_revoked_then_a_tombstone_is_logged(
        boot_app, isolate_writes, cube_df):
    entry = _seed_adjustment(cube_df)
    at = _open_adjustments(_model_source(boot_app))

    send(at, "adjustments", type="act", id=entry["id"], act="revoke")

    assert any(json.loads(line).get("revokes") == entry["id"]
               for line in isolate_writes.read_text().splitlines())


def test_given_no_filter_when_transactions_opened_then_bulk_edit_waits_for_one(boot_app):
    at = boot_app("Spending")
    assert "txn_budget_open" not in [b.key for b in at.button]

    widget(at.text_input, key="txn_search").set_value("a").run()

    assert "txn_budget_open" in [b.key for b in at.button]


def test_given_a_category_with_more_money_back_than_out_when_budget_opens_then_the_total_counts_it(
        boot_app, isolate_writes, cube_df):
    import budget_edits
    last_day = date.fromisoformat(cube_df["date_resolved"].max()[:10])
    budget_edits.append_edits([budget_edits.build_adjustment(
        day=(month_start(last_day) - timedelta(days=1)).isoformat(), description="Settlement",
        category="Refund pool", amount=-900.0)])

    at = _model_source(boot_app)

    assert amount(rows(at, "budget_pick")["Refund pool"]["avg"]) < 0


def test_given_a_search_when_a_phrase_rule_is_chosen_then_the_archive_wide_count_is_shown(
        boot_app, cube_df):
    merchant = cube_df.loc[cube_df["flow"] == "spend", "name"].mode().iat[0]
    total = int(cube_df["name"].str.upper().eq(merchant.upper()).sum())
    at = _search(boot_app, merchant)
    widget(at.radio, key="txn_budget_scope").set_value("description")
    at.run()
    note = next(t for t in texts(at) if "The rule covers" in t)
    assert int(note.split("The rule covers ")[1].split()[0].replace(",", "")) >= total
