"""Manual edit intents: construction, the append-only log, matching, replay, stickiness.

The contract under test (src/manual.py + the transformer wiring): an intent appended to
the log is re-applied on EVERY run — it survives a --full re-audit, catches a merchant's
future transactions, skips the (expensive) LLM stage on covered rows, and a revoke hands
the row back to the pipeline. All offline; the LLM is a recording stub.
"""
import json

import pytest

import persister
import src.transformer as tr
from src.incremental import HASH_PENDING_REVOKED, SOURCE_HASH_FIELD
from src.manual import (
    ManualIndex,
    append_intent,
    apply_manual_edits,
    build_intent,
    build_revoke,
    load_intents,
    resolve_intents,
    run_edit_session,
    search_rows,
)
from src.pfc_taxonomy import DETAILED, PRIMARY
from src.schema import PROCESS_CONFIDENCE, set_provenance, set_review_flag
from src.transformer import transform

COFFEE = ("FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE")
FLIGHTS = ("TRAVEL", "TRAVEL_FLIGHTS")
PLAID_ORIGINAL = ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE")


def _intent(record, scope="transaction", cat=COFFEE, **kw):
    return build_intent(scope=scope, primary=cat[0], detailed=cat[1], record=record, **kw)


def given_a_record_when_txn_intent_built_then_match_and_snapshot_captured(make_record):
    it = _intent(make_record())
    assert it["match"] == {"transaction_id": "txn_1"}
    assert it["set"] == {"primary": COFFEE[0], "detailed": COFFEE[1]}
    assert it["snapshot"]["merchant_name"] == "Blue Bottle Coffee"
    assert it["snapshot"]["before_primary"] == "GENERAL_MERCHANDISE"


def given_a_corrected_record_when_intent_built_then_snapshot_keeps_plaid_original(
        make_record):
    rec = make_record()
    set_provenance(rec, *FLIGHTS, "mechanical", "pos:cot*flt", "HIGH")
    snap = _intent(rec)["snapshot"]
    assert snap["before_primary"] == "TRAVEL"              # the value being overridden
    assert snap["before_step"] == "mechanical"             # ...and which stage wrote it
    assert snap["plaid_primary"] == "GENERAL_MERCHANDISE"  # Plaid's true original


def given_a_record_when_merchant_intent_built_then_both_merchant_keys_captured(
        make_record):
    it = _intent(make_record(), scope="merchant")
    assert it["match"] == {"merchant_entity_id": "ent_bluebottle",
                           "merchant_name_normalized": "blue bottle coffee"}


def given_an_invalid_category_when_intent_built_then_raises(make_record):
    with pytest.raises(ValueError):
        build_intent(scope="transaction", primary="TRAVEL", detailed="NOT_A_REAL_LEAF",
                     record=make_record())


def given_no_merchant_identity_when_merchant_intent_built_then_raises(make_record):
    rec = make_record(merchant_entity_id=None, merchant_name=None)
    with pytest.raises(ValueError):
        _intent(rec, scope="merchant")


def given_intents_appended_when_loaded_and_resolved_then_order_preserved(
        tmp_path, make_record):
    path = str(tmp_path / "edits.jsonl")
    a = append_intent(path, _intent(make_record()))
    b = append_intent(path, _intent(make_record(transaction_id="txn_2"), cat=FLIGHTS))
    assert [it["id"] for it in resolve_intents(load_intents(path))] == [a["id"], b["id"]]


def given_a_corrupt_line_when_loaded_then_skipped_loudly_and_rest_survive(
        tmp_path, make_record, capsys):
    path = str(tmp_path / "edits.jsonl")
    append_intent(path, _intent(make_record()))
    with open(path, "a", encoding="utf-8") as f:
        f.write("{not json\n")
    append_intent(path, _intent(make_record(transaction_id="txn_2")))
    assert len(load_intents(path)) == 2
    assert "corrupt line" in capsys.readouterr().err


def given_a_revoke_when_resolved_then_intent_and_tombstone_dropped(make_record):
    it = _intent(make_record())
    keep = _intent(make_record(transaction_id="txn_2"))
    resolved = resolve_intents([it, keep, build_revoke(it["id"])])
    assert [x["id"] for x in resolved] == [keep["id"]]


def given_unknown_match_fields_when_resolved_then_intent_skipped(make_record, capsys):
    it = _intent(make_record())
    it["match"]["description_contains"] = "AMZN"   # a future predicate
    assert resolve_intents([it]) == []
    assert "unrecognized match field" in capsys.readouterr().err


def given_an_invalid_category_in_the_log_when_resolved_then_intent_skipped(
        make_record, capsys):
    it = _intent(make_record())
    it["set"]["detailed"] = "HAND_EDITED_TYPO"      # e.g. a hand-edited log line
    assert resolve_intents([it]) == []
    assert "not a valid PFC pair" in capsys.readouterr().err


def given_txn_and_newer_merchant_intents_when_matched_then_transaction_scope_wins(
        make_record):
    rec = make_record()
    txn_it = _intent(rec)                                   # older but specific
    merch_it = _intent(rec, scope="merchant", cat=FLIGHTS)  # newer but broad
    assert ManualIndex([txn_it, merch_it]).match(rec)["id"] == txn_it["id"]


def given_two_merchant_intents_when_matched_then_latest_wins(make_record):
    rec = make_record()
    old = _intent(rec, scope="merchant")
    new = _intent(rec, scope="merchant", cat=FLIGHTS)
    assert ManualIndex([old, new]).match(rec)["id"] == new["id"]


def given_same_name_but_different_entity_ids_when_matched_then_name_match_vetoed(
        make_record):
    it = _intent(make_record(), scope="merchant")           # ent_bluebottle + name
    impostor = make_record(transaction_id="txn_9", merchant_entity_id="ent_other")
    assert ManualIndex([it]).match(impostor) is None


def given_a_row_without_entity_id_when_matched_then_name_fallback_applies(make_record):
    it = _intent(make_record(), scope="merchant")
    row = make_record(transaction_id="txn_9", merchant_entity_id=None)
    assert ManualIndex([it]).match(row)["id"] == it["id"]


def given_a_covered_flagged_row_when_applied_then_manual_provenance_and_flag_cleared(
        make_record):
    rec = make_record()
    set_review_flag(rec, *FLIGHTS, "llm disagreed", "HIGH", "llm")
    summary = apply_manual_edits({"txn_1": rec}, ManualIndex([_intent(rec)]))
    pfc = rec["personal_finance_category"]
    assert (pfc["primary"], pfc["detailed"]) == COFFEE
    assert pfc["confidence_level"] == "CORRECTED"
    assert rec["category_update_step"] == "manual"
    assert rec["original_pf_category_primary"] == "GENERAL_MERCHANDISE"
    assert rec["category_review_flag"] == ""                # human outranks the flag
    assert len(summary["applied"]) == 1


def given_an_applied_intent_when_replayed_then_idempotent_no_churn(make_record):
    rec = make_record()
    idx = ManualIndex([_intent(rec)])
    apply_manual_edits({"txn_1": rec}, idx)
    second = apply_manual_edits({"txn_1": rec}, idx)
    assert second["applied"] == []
    assert second["already"] == 1


def given_a_revoked_intent_when_replayed_then_row_reverted_and_marked_for_reaudit(
        make_record):
    rec = make_record()
    it = _intent(rec)
    apply_manual_edits({"txn_1": rec}, ManualIndex([it]))
    summary = apply_manual_edits(
        {"txn_1": rec}, ManualIndex(resolve_intents([it, build_revoke(it["id"])])))
    pfc = rec["personal_finance_category"]
    assert (pfc["primary"], pfc["detailed"]) == PLAID_ORIGINAL
    assert pfc["confidence_level"] == "LOW"                 # Plaid's original restored
    assert rec["category_update_step"] == ""
    assert rec[SOURCE_HASH_FIELD] == HASH_PENDING_REVOKED   # full re-audit next run
    assert summary["reverted"] == ["txn_1"]


def given_a_revoked_intent_when_replayed_then_audit_stamp_advances(make_record):
    """A revert changes audit content, so it must outrank a peer's untouched copy.

    Without the stamp the reverted row ties the pre-revert stamp still held on the
    other machine, and `_newer_audit_wins` keeps REMOTE on a tie — undoing the revert.
    """
    rec = make_record()
    it = _intent(rec)
    apply_manual_edits({"txn_1": rec}, ManualIndex([it]))
    stale = "2000-01-01T00:00:00.000000+00:00"
    rec["category_audited_at"] = stale
    apply_manual_edits(
        {"txn_1": rec}, ManualIndex(resolve_intents([it, build_revoke(it["id"])])))
    assert rec["category_audited_at"] > stale


def given_an_intent_for_a_pruned_row_when_replayed_then_orphan_reported_store_untouched(
        make_record):
    gone = _intent(make_record(transaction_id="txn_gone"))
    rec = make_record()
    summary = apply_manual_edits({"txn_1": rec}, ManualIndex([gone]))
    assert summary["orphans"] == [gone["id"]]
    assert rec["personal_finance_category"]["primary"] == "GENERAL_MERCHANDISE"


def given_a_covered_row_when_transformed_then_llm_never_sees_it(
        make_record, store_of, FakeLLM_cls):
    covered = make_record()
    other = make_record(transaction_id="txn_2", merchant_name="Delta",
                        merchant_entity_id="ent_delta", name="DELTA AIR",
                        original_description="DELTA AIR LINES", website=None)
    llm = FakeLLM_cls()
    transform(store_of(covered, other), llm=llm, manual=ManualIndex([_intent(covered)]))
    assert {i["merchant_name"] for i in llm.seen_items} == {"Delta"}


class _RecordingLLM:
    """CategoryLLM stand-in: records every batch item, changes nothing, completes OK."""

    def __init__(self):
        self.ran_ok = False
        self.seen: list[dict] = []

    def categorize(self, items):
        self.seen.extend(items)
        self.ran_ok = True
        return {}


def _run(tmp_path, monkeypatch, records, *, edits_path, full=False, llm=None):
    """Drive the real ``run()`` offline (no Drive, stubbed LLM, default selection)."""
    monkeypatch.setattr(tr, "CategoryLLM",
                        lambda debug=False: llm if llm is not None else _RecordingLLM())
    inp = tmp_path / "input.jsonl"
    inp.write_text("".join(json.dumps(r) + "\n" for r in records))
    out_jsonl = str(tmp_path / "out.jsonl")
    tr.run(input_path=str(inp), out_jsonl=out_jsonl, out_csv=str(tmp_path / "out.csv"),
           flags_csv=str(tmp_path / "flags.csv"), log_path=str(tmp_path / "log.jsonl"),
           levels=set(PROCESS_CONFIDENCE), memory_path=None, do_drive=False,
           no_llm=False, debug=False, full=full, edits_path=edits_path)
    return persister.load_jsonl(out_jsonl)


def given_a_full_reaudit_when_intent_exists_then_manual_edit_survives(
        tmp_path, monkeypatch, make_record):
    edits = str(tmp_path / "edits.jsonl")
    append_intent(edits, _intent(make_record()))
    store = _run(tmp_path, monkeypatch, [make_record()], edits_path=edits)
    assert store["txn_1"]["category_update_step"] == "manual"
    assert store["txn_1"]["personal_finance_category"]["detailed"] == COFFEE[1]
    # --full re-derives every row from pristine input — the replay must re-assert it.
    store = _run(tmp_path, monkeypatch, [make_record()], edits_path=edits, full=True)
    assert store["txn_1"]["category_update_step"] == "manual"
    assert store["txn_1"]["personal_finance_category"]["detailed"] == COFFEE[1]


def given_a_second_incremental_run_when_nothing_changed_then_no_new_log_entries(
        tmp_path, monkeypatch, make_record):
    edits = str(tmp_path / "edits.jsonl")
    append_intent(edits, _intent(make_record()))
    _run(tmp_path, monkeypatch, [make_record()], edits_path=edits)
    log = (tmp_path / "log.jsonl").read_text().splitlines()
    assert len(log) == 1                                    # exactly the manual apply
    assert json.loads(log[0])["step"] == "manual"
    _run(tmp_path, monkeypatch, [make_record()], edits_path=edits)
    assert (tmp_path / "log.jsonl").read_text().splitlines() == log   # no churn


def given_a_merchant_intent_when_new_txn_arrives_later_then_categorized_without_llm(
        tmp_path, monkeypatch, make_record):
    edits = str(tmp_path / "edits.jsonl")
    append_intent(edits, _intent(make_record(), scope="merchant"))
    _run(tmp_path, monkeypatch, [make_record()], edits_path=edits)
    llm = _RecordingLLM()
    newcomer = make_record(transaction_id="txn_2", name="SQ *BLUE BOTTLE 99")
    store = _run(tmp_path, monkeypatch, [make_record(), newcomer],
                 edits_path=edits, llm=llm)
    assert store["txn_2"]["category_update_step"] == "manual"
    assert store["txn_2"]["personal_finance_category"]["detailed"] == COFFEE[1]
    assert llm.seen == []          # covered → the expensive stage skipped entirely


def given_no_edits_file_when_run_then_pipeline_unaffected(
        tmp_path, monkeypatch, make_record):
    store = _run(tmp_path, monkeypatch, [make_record()],
                 edits_path=str(tmp_path / "missing.jsonl"))
    assert store["txn_1"]["category_update_step"] == ""


def given_a_store_when_searched_then_text_and_id_lookups_work(make_record, store_of):
    store = store_of(make_record(), make_record(transaction_id="txn_2",
                                                merchant_name="Delta",
                                                name="DELTA AIR",
                                                original_description="DELTA AIR LINES"))
    assert [tid for tid, _ in search_rows(store, "blue bottle")] == ["txn_1"]
    assert [tid for tid, _ in search_rows(store, "id:txn_2")] == ["txn_2"]
    assert search_rows(store, "no such merchant") == []


def _driver(answers):
    answers = list(answers)
    return lambda _prompt="": answers.pop(0)


@pytest.fixture
def _tty(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)


def given_a_scripted_session_when_row_edited_then_intent_appended(
        tmp_path, make_record, _tty):
    edits = str(tmp_path / "edits.jsonl")
    store = {"txn_1": make_record()}
    answers = ["blue bottle", "0",
               str(PRIMARY.index(COFFEE[0])),
               str(DETAILED[COFFEE[0]].index(COFFEE[1])),
               "t", "it is a cafe", "q"]
    n = run_edit_session(store, edits, input_fn=_driver(answers), out=lambda *a: None)
    assert n == 1
    (it,) = resolve_intents(load_intents(edits))
    assert it["scope"] == "transaction"
    assert it["match"] == {"transaction_id": "txn_1"}
    assert it["set"] == {"primary": COFFEE[0], "detailed": COFFEE[1]}
    assert it["note"] == "it is a cafe"
    assert it["source"] == "cli"


def given_a_scripted_session_when_revoke_issued_then_intent_retired(
        tmp_path, make_record, _tty):
    edits = str(tmp_path / "edits.jsonl")
    it = append_intent(edits, _intent(make_record()))
    n = run_edit_session({}, edits, input_fn=_driver([f"revoke {it['id']}", "q"]),
                         out=lambda *a: None)
    assert n == 1
    assert resolve_intents(load_intents(edits)) == []


# ── dismissals: reject a suggestion without changing the category ─────────────

def _flagged(make_record, tid="t_dis"):
    rec = make_record(transaction_id=tid)
    set_review_flag(rec, COFFEE[0], COFFEE[1], "looks like coffee", "MEDIUM", "llm")
    return rec


def given_a_dismissed_suggestion_when_replayed_then_flag_cleared_and_category_untouched(
        make_record):
    from src.manual import build_dismissal, resolve_dismissals
    rec = _flagged(make_record)
    before = dict(rec["personal_finance_category"])
    entries = [build_dismissal(rec)]
    index = ManualIndex(resolve_intents(entries), resolve_dismissals(entries))

    summary = apply_manual_edits({rec["transaction_id"]: rec}, index)

    assert summary["dismissed"] == [rec["transaction_id"]]
    assert not rec["category_review_flag"] and rec["personal_finance_category"] == before
    assert rec.get("category_update_step", "") != "manual"


def given_a_dismissal_when_a_different_suggestion_is_raised_then_it_still_shows(make_record):
    from src.manual import build_dismissal, resolve_dismissals
    rec = _flagged(make_record)
    entries = [build_dismissal(rec)]
    other = DETAILED["TRAVEL"][0]
    set_review_flag(rec, "TRAVEL", other, "actually travel", "MEDIUM", "claude")

    apply_manual_edits({rec["transaction_id"]: rec},
                       ManualIndex([], resolve_dismissals(entries)))

    assert rec["category_review_flag"] and rec["category_review_detailed"] == other


def given_a_revoked_dismissal_when_resolved_then_it_no_longer_applies(make_record):
    from src.manual import build_dismissal, resolve_dismissals
    d = build_dismissal(_flagged(make_record))
    assert resolve_dismissals([d, build_revoke(d["id"])]) == {}
    assert resolve_intents([d]) == []       # a dismissal is never read as an edit


def given_a_row_without_a_suggestion_when_dismissal_built_then_raises(make_record):
    from src.manual import build_dismissal
    with pytest.raises(ValueError):
        build_dismissal(make_record(transaction_id="t_plain"))


# ── description scope: the rule that reaches merchant-less rows ───────────────

def _ach(make_record, tid, name):
    return make_record(transaction_id=tid, name=name, original_description=name,
                       merchant_name=None, merchant_entity_id=None)


def given_a_description_intent_when_matched_then_it_covers_same_payee_rows_only(make_record):
    first = _ach(make_record, "a1", "ACME LOAN DES:MTG PMT ID:XXXXX11111 INDN:J DOE")
    later = _ach(make_record, "a2", "ACME LOAN DES:MTG PMT ID:XXXXX22222 INDN:J DOE")
    other = _ach(make_record, "a3", "ACME LOANER TOOLS 42")
    it = build_intent(scope="description", primary=COFFEE[0], detailed=COFFEE[1],
                      record=first, phrase="Acme Loan")
    index = ManualIndex(resolve_intents([it]))
    assert it["match"] == {"description_contains": "acme loan"}
    assert index.match(first) is it and index.match(later) is it
    assert index.match(other) is None                   # whole tokens: 'loaner' ≠ 'loan'


def given_merchant_and_description_intents_when_matched_then_the_narrower_scope_wins(
        make_record):
    rec = make_record(name="SQ *BLUE BOTTLE COFFEE")
    by_desc = build_intent(scope="description", primary=FLIGHTS[0], detailed=FLIGHTS[1],
                           record=rec, phrase="blue bottle")
    by_merchant = _intent(rec, scope="merchant")
    index = ManualIndex(resolve_intents([by_merchant, by_desc]))    # description is newer
    assert index.match(rec)["id"] == by_merchant["id"]


def given_a_too_short_or_non_matching_phrase_when_built_then_raises(make_record):
    rec = _ach(make_record, "a4", "CITY WATER DEPT 0042")
    for phrase in ("0042", "wa", "gas company"):
        with pytest.raises(ValueError):
            build_intent(scope="description", primary=COFFEE[0], detailed=COFFEE[1],
                         record=rec, phrase=phrase)


def given_a_description_intent_when_replayed_then_future_rows_are_covered_and_revocable(
        make_record):
    seen = _ach(make_record, "b1", "CITY WATER DEPT 0042")
    it = build_intent(scope="description", primary=COFFEE[0], detailed=COFFEE[1],
                      record=seen, phrase="city water dept")
    future = _ach(make_record, "b2", "CITY WATER DEPT 0077")
    store = {"b1": seen, "b2": future}
    apply_manual_edits(store, ManualIndex(resolve_intents([it])))
    assert future["category_update_reason"] == f"manual:description:{it['id']}"

    apply_manual_edits(store, ManualIndex(resolve_intents([it, build_revoke(it["id"])])))
    assert future["category_update_step"] == "" and future[SOURCE_HASH_FIELD] == \
        HASH_PENDING_REVOKED


def given_budget_actions_in_the_log_when_resolved_then_skipped_without_a_warning(
        make_record, capsys):
    budget = {"id": "b1", "action": "budget_edit", "scope": "transaction",
              "match": {"transaction_id": "txn_1"}, "set": {"budget_category": "House"}}
    adjust = {"id": "b2", "action": "budget_adjust", "set": {"amount": -10.0}}
    review = {"id": "b3", "action": "budget_review", "set": {"reviewed": {"txn_1": "House"}}}
    alias = {"id": "b4", "action": "merchant_alias", "match": {"merchant_id": "a"},
             "set": {"into": "b", "name": "B"}}
    edit = _intent(make_record())

    assert resolve_intents([budget, adjust, review, alias, edit]) == [edit]
    assert capsys.readouterr().err == ""


def given_a_budget_intent_that_is_revoked_when_resolved_then_the_edit_still_resolves(make_record):
    budget = {"id": "b1", "action": "budget_edit", "scope": "transaction",
              "match": {"transaction_id": "txn_1"}, "set": {"budget_category": "House"}}
    edit = _intent(make_record())

    assert resolve_intents([budget, build_revoke("b1"), edit]) == [edit]


def given_unknown_action_other_than_budget_ones_when_resolved_then_still_warned(capsys):
    assert resolve_intents([{"id": "x", "action": "mystery"}]) == []
    assert "unknown action" in capsys.readouterr().err


def given_each_scope_when_match_built_then_it_equals_the_intents_match(make_record):
    from src.manual import build_match
    rec = make_record(name="Blue Bottle Coffee Roasters", original_description="")

    for scope, phrase in (("transaction", None), ("merchant", None), ("description", "blue bottle")):
        assert build_match(scope, rec, phrase) == _intent(rec, scope=scope, phrase=phrase)["match"]


def given_bad_match_input_when_built_then_value_error(make_record):
    from src.manual import build_match
    with pytest.raises(ValueError):
        build_match("transaction", make_record(transaction_id=None))
    with pytest.raises(ValueError):
        build_match("description", make_record(), "ab")
    with pytest.raises(ValueError):
        build_match("galaxy", make_record())


def given_valid_and_defective_matches_when_checked_then_the_problem_is_named():
    from src.manual import match_problem
    assert match_problem("transaction", {"transaction_id": "t1"}) is None
    assert match_problem("merchant", {"merchant_name_normalized": "costco"}) is None
    assert match_problem("description", {"description_contains": "blue bottle"}) is None
    assert "without a transaction_id" in match_problem("transaction", {})
    assert "entity id or name" in match_problem("merchant", {})
    assert "usable phrase" in match_problem("description", {"description_contains": "ab"})
    assert "unrecognized match field" in match_problem("transaction", {"transaction_id": "t", "x": 1})
    assert "unknown scope" in match_problem("galaxy", {})


def given_session_cut_short_when_editing_then_saved_intents_are_counted(
        tmp_path, make_record, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    edits = str(tmp_path / "edits.jsonl")
    pinned = append_intent(edits, build_intent(
        scope="transaction", primary="TRAVEL", detailed="TRAVEL_FLIGHTS", record=make_record()))
    answers = iter([f"revoke {pinned['id']}"])

    def answer(_prompt):
        try:
            return next(answers)
        except StopIteration:
            raise EOFError from None

    assert run_edit_session({}, edits, input_fn=answer, out=lambda *a: None) == 1


def given_newer_intent_for_a_namesake_when_matched_then_the_older_name_rule_still_applies(
        make_record):
    by_name = build_intent(scope="merchant", primary="TRAVEL", detailed="TRAVEL_FLIGHTS",
                           record=make_record(merchant_entity_id=None))
    namesake = build_intent(scope="merchant", primary="TRAVEL", detailed="TRAVEL_LODGING",
                            record=make_record(merchant_entity_id="ent_other"))

    matched = ManualIndex([by_name, namesake]).match(make_record(merchant_entity_id="ent_mine"))

    assert matched is by_name


def given_a_corrupt_line_in_the_log_when_loaded_then_it_is_reported_and_kept(tmp_path, monkeypatch):
    from src import manual
    reported = tmp_path / "issues"
    monkeypatch.setenv("SPEND_DATA_ISSUES", str(reported))
    log = tmp_path / "manual_edits.jsonl"
    log.write_text('{"id": "a"}\n{"id": "b", "ac\n')

    assert manual.load_intents(str(log)) == [{"id": "a"}]
    assert (tmp_path / "manual_edits.jsonl.damaged").read_text() == '{"id": "b", "ac\n'
    assert "corrupt line 2" in reported.read_text()
