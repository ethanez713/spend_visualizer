"""What survives when a row is audited again: decisions people and Claude made about it,
and the stamp that says when its audit content last really changed."""
import json

import persister
import pytest

import src.transformer as tr
from src.claude_audit import apply_verdicts
from src.incremental import HASH_PENDING_LLM, SOURCE_HASH_FIELD, classify, source_hash
from src.manual import append_intent, build_intent
from src.review import repick_flag

COFFEE = ("FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE")


@pytest.fixture
def run(tmp_path):
    """Run the real pipeline over ``rows``; the output store carries over between calls."""
    out = tmp_path / "out.jsonl"

    def _run(rows, prior=None, **options):
        if prior is not None:
            persister.save_jsonl(str(out), prior)
        source = tmp_path / "in.jsonl"
        source.write_text("".join(json.dumps(row) + "\n" for row in rows))
        settings = {"levels": set(tr.PROCESS_CONFIDENCE), "memory_path": None, "do_drive": False,
                    "no_llm": True, "debug": False, **options}
        tr.run(input_path=str(source), out_jsonl=str(out), out_csv=str(tmp_path / "out.csv"),
               flags_csv=str(tmp_path / "flags.csv"), log_path=str(tmp_path / "log.jsonl"),
               **settings)
        return persister.load_jsonl(str(out))
    return _run


def _category(record):
    pfc = record["personal_finance_category"]
    return pfc["primary"], pfc["detailed"]


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("stored_hash", ["as audited", HASH_PENDING_LLM])
def given_reviewed_row_when_plaid_only_revises_its_logo_then_the_pick_stands(
        run, make_record, full, stored_hash):
    store = run([make_record()])
    repick_flag(store["txn_1"], *COFFEE)
    if stored_hash == HASH_PENDING_LLM:
        store["txn_1"][SOURCE_HASH_FIELD] = HASH_PENDING_LLM

    after = run([make_record(logo_url="https://example/new.png")], prior=store, full=full)

    assert _category(after["txn_1"]) == COFFEE
    assert after["txn_1"]["logo_url"] == "https://example/new.png"


def given_reviewed_row_when_it_becomes_another_purchase_then_it_is_audited_again(make_record):
    prior = make_record(category_update_step="review")
    prior[SOURCE_HASH_FIELD] = source_hash(make_record())

    delta = classify({"txn_1": make_record(amount=99.0)}, {"txn_1": prior})

    assert delta.changed == ["txn_1"]


def given_claude_reviewed_rows_when_reaudited_in_full_then_not_asked_about_again(run, make_record):
    rows = [make_record(), make_record(transaction_id="txn_2")]
    store = run(rows)
    apply_verdicts(store, [
        {"transaction_id": "txn_1", "verdict": "ok"},
        {"transaction_id": "txn_2", "verdict": "flag", "primary": COFFEE[0],
         "detailed": COFFEE[1], "reason": "a coffee shop"}])

    after = run(rows, prior=store, full=True)

    assert after["txn_1"]["claude_audited_at"] == store["txn_1"]["claude_audited_at"]
    assert after["txn_2"]["category_review_source"] == "claude"
    assert after["txn_2"]["category_review_reason"] == "a coffee shop"


def given_claude_flag_rejected_in_review_when_reaudited_then_it_stays_rejected(run, make_record):
    store = run([make_record()])
    store["txn_1"]["claude_audited_at"] = "2026-01-20T00:00:00+00:00"

    after = run([make_record()], prior=store, full=True)

    assert after["txn_1"]["category_review_flag"] == ""


def given_row_pinned_by_an_intent_when_reaudited_then_neither_stamped_nor_logged_again(
        run, make_record, tmp_path):
    edits = tmp_path / "edits.jsonl"
    append_intent(str(edits), build_intent(scope="transaction", primary=COFFEE[0],
                                           detailed=COFFEE[1], record=make_record()))
    first = run([make_record()], edits_path=str(edits))
    first["txn_1"]["category_audited_at"] = "2026-01-01T00:00:00+00:00"
    logged = (tmp_path / "log.jsonl").read_text()

    again = run([make_record()], prior=first, edits_path=str(edits), full=True)

    assert again["txn_1"]["category_audited_at"] == "2026-01-01T00:00:00+00:00"
    assert (tmp_path / "log.jsonl").read_text() == logged
