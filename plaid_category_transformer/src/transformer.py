"""The pipeline: audit & re-categorize Plaid rows (ALL confidence levels), then persist.

Pipeline:
  1. **Select** rows to audit by ``personal_finance_category.confidence_level``. The
     default (``config.AUDIT_CONFIDENCE_LEVELS``) audits EVERY row — even HIGH / VERY_HIGH,
     which have been observed wrong.
  2. **Stage 1 — mechanical rules** (``rules``): deterministic, uses all signals. A
     ``trust="auto"`` hit (entity-id memory, specific COT* prefixes) overwrites in place; a
     ``trust="flag"`` hit (loose keyword/website/TST*, name-memory) is only a suggestion.
  3. **Stage 2 — local LLM** (``llm``): a REVIEWER, not an author. It runs on all selected
     rows and sees the schema + vendored taxonomy + signals + the mechanical suggestion, but
     by default it never overwrites — it only flags disagreements. Skips if Ollama is down.
  4. **Authority** (``authority.decide`` + ``config.LLM_AUTHORITY``): most-trusted signal wins.
     Trusted Plaid labels (HIGH/VERY_HIGH) are never auto-changed by the LLM, only flagged.
  5. **Provenance / review** (``schema``): an APPLIED change saves originals to
     ``original_*``, overwrites in place, sets the ``CORRECTED`` sentinel and the stage; a
     FLAG writes the ``category_review_*`` columns and leaves the category untouched.
  6. **Persist** via ``persister``: ``save_jsonl`` + ``derive_csv`` + optional Drive push.

Flagged rows are adjudicated later by the interactive ``review`` session (accept → applies
the suggestion + teaches merchant memory so it's a ``trust="auto"`` hit next run; reject;
or re-pick). The ``category_update_step`` of an applied change is ``"mechanical"`` (a rule),
``"llm"`` (an LLM auto-apply), ``"review"`` (a human-accepted flag), or ``"manual"`` (a
replayed edit intent).

A final stage (``manual``) replays the human edit intents from ``data/manual_edits.jsonl``
over the full store every run — the highest authority. Rows covered by an intent skip
Stages 1–2 entirely (the verdict is predetermined; no LLM call is wasted), and the replay
makes manual edits survive ``--full`` re-audits and upstream row changes.
"""
from __future__ import annotations

import json
import lzma
import os
import sys
from datetime import datetime

import persister

from .authority import decide
from .claude_audit import carry_claude_review
from .config import LLM_AUTHORITY
from .drive import adopt_drive_head, conflict_log_path, push_outputs
from .incremental import (
    HASH_PENDING_LLM,
    SOURCE_HASH_FIELD,
    audit_content_equal,
    classify,
    same_purchase,
    source_hash,
)
from .llm import CategoryLLM
from .manual import ManualIndex, apply_manual_edits, load_index
from .outputs import save_outputs, write_category_log
from .rules import MerchantMemory, RefundIndex, RuleHit, apply_rules
from .schema import (
    PROCESS_CONFIDENCE,
    ensure_new_columns,
    set_provenance,
    set_review_flag,
    should_process,
    stamp_audited_at,
)


def load_input(path: str) -> dict[str, dict]:
    """Load the input store into ``{transaction_id: record}``.

    ``.xz`` → the ``transactions`` raw store (xz-compressed JSONL); anything else →
    plain JSONL via ``persister.load_jsonl`` (the canonical persister store).
    """
    if path.endswith(".xz"):
        store: dict[str, dict] = {}
        with lzma.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                store[rec["transaction_id"]] = rec
        return store
    return persister.load_jsonl(path)


def _build_item(idx: int, record: dict, mech: RuleHit | None) -> dict:
    """Assemble the per-row signal dict handed to the LLM (GLOBAL row_index = ``idx``)."""
    pfc = record.get("personal_finance_category") or {}
    item = {
        "row_index": idx,
        "merchant_name": record.get("merchant_name"),
        "name": record.get("name"),
        "original_description": record.get("original_description"),
        "counterparties": record.get("counterparties") or [],
        "website": record.get("website"),
        "payment_channel": record.get("payment_channel"),
        "amount": record.get("amount"),
        "current_primary": pfc.get("primary"),
        "current_detailed": pfc.get("detailed"),
        "current_confidence": pfc.get("confidence_level"),
    }
    if mech is not None:
        item["suggested_primary"] = mech.primary
        item["suggested_detailed"] = mech.detailed
    return item


def transform(store: dict[str, dict], *, levels=PROCESS_CONFIDENCE,
              memory: MerchantMemory | None = None, llm=None, authority=LLM_AUTHORITY,
              manual: ManualIndex | None = None, refunds: RefundIndex | None = None):
    """Audit ``store`` in place. Returns ``(store, changes, flags)``.

    ``changes`` — rows whose category was APPLIED (mechanical 'auto' rule, or an LLM
    auto-apply when ``LLM_AUTHORITY`` permits). ``flags`` — rows left untouched but carrying
    a pending suggestion for human review (the LLM, or a loose mechanical rule, disagreed).
    ``llm`` is any object with ``categorize(items) -> {row_index: decision}`` (tests inject a
    fake); ``None`` means "no LLM stage" (mechanical rules only). A row covered by a manual
    edit intent (``manual``) skips the audit entirely — its verdict is predetermined, so an
    LLM call (and a flag that would be instantly cleared) would be wasted; the manual stage
    applies the intent after the audit.
    """
    selected = [(tid, rec) for tid, rec in store.items()
                if should_process(rec, levels)
                and (manual is None or manual.match(rec) is None)]

    # Stage 1 — mechanical (build the LLM batch with suggestions attached).
    items: list[dict] = []
    mech_by_index: dict[int, RuleHit] = {}
    for idx, (_tid, rec) in enumerate(selected):
        mech = apply_rules(rec, memory, refunds)
        if mech is not None:
            mech_by_index[idx] = mech
        items.append(_build_item(idx, rec, mech))

    # Stage 2 — LLM (reviewer) on all selected rows.
    decisions = llm.categorize(items) if llm is not None else {}

    # Resolve under the authority model: apply, flag, or skip.
    changes: list[dict] = []
    flags: list[dict] = []
    for idx, (tid, rec) in enumerate(selected):
        mech = mech_by_index.get(idx)
        pfc = rec.get("personal_finance_category") or {}
        orig_primary, orig_detailed = pfc.get("primary"), pfc.get("detailed")
        dec = decide(rec, mech, decisions.get(idx), authority=authority)

        if dec.action == "apply":
            if set_provenance(rec, dec.primary, dec.detailed, dec.source, dec.reason,
                              dec.confidence):
                changes.append({
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "transaction_id": tid,
                    "original_primary": orig_primary, "original_detailed": orig_detailed,
                    "new_primary": dec.primary, "new_detailed": dec.detailed,
                    "step": dec.source, "reason": dec.reason,
                })
        elif dec.action == "flag":
            if set_review_flag(rec, dec.primary, dec.detailed, dec.reason, dec.confidence,
                               dec.source):
                flags.append({
                    "transaction_id": tid,
                    "current_primary": orig_primary, "current_detailed": orig_detailed,
                    "suggested_primary": dec.primary, "suggested_detailed": dec.detailed,
                    "source": dec.source, "reason": dec.reason, "confidence": dec.confidence,
                })

    # Uniform schema: every output record carries the provenance + review columns.
    for rec in store.values():
        ensure_new_columns(rec)

    return store, changes, flags


def run(*, input_path: str, out_jsonl: str, out_csv: str, flags_csv: str, log_path: str,
        levels: set[str], memory_path: str | None, do_drive: bool,
        no_llm: bool, debug: bool, full: bool = False, force_push: bool = False,
        edits_path: str | None = None, defer_llm: bool = False) -> None:
    input_store = load_input(input_path)
    if not input_store:
        # Guard against mass deletion: an empty input (e.g. a failed upstream fetch) must
        # NOT be read as "every categorized row was removed". Leave the stores untouched.
        print(f"No transactions found in {input_path} — nothing to do "
              "(stores left intact; no pruning).")
        return
    print(f"Loaded {len(input_store)} transaction(s) from {input_path}")

    # Incremental delta: diff the input against the prior categorized store so we audit only
    # new/changed rows, carry the rest forward, and prune rows gone upstream.
    prior = persister.load_jsonl(out_jsonl) if os.path.isfile(out_jsonl) else {}

    # Before any work (the LLM stage is expensive) or any write: rebase onto the Drive
    # head so the other machine's audits/corrections are carried forward, not clobbered.
    if do_drive:
        prior = adopt_drive_head(prior, edits_path=edits_path, force_push=force_push,
                                 conflict_log=conflict_log_path(out_jsonl))
    delta = classify(input_store, prior, full=full)
    print(f"  Delta vs prior store: {len(delta.new)} new, {len(delta.changed)} changed, "
          f"{len(delta.carryover)} unchanged (carried forward), "
          f"{len(delta.removed)} removed.")

    # Prune-legitimacy gate: in the durable input store the ONLY rows that ever
    # legitimately disappear are settled pendings — posted rows are never deleted
    # upstream (stale ones are only FLAGGED, see transactions/overfetch). A
    # "removed" POSTED row therefore means the input is stale or truncated (e.g.
    # categorize run against an old raw store), and pruning it would shrink the
    # shared store. Stop before any audit, write, or push.
    bad_prunes = [tid for tid in delta.removed if not prior[tid].get("pending")]
    if bad_prunes:
        sys.exit(
            f"  prune gate: STOP — the input is missing {len(bad_prunes)} POSTED "
            f"row(s) the store already has (e.g. {', '.join(sorted(bad_prunes)[:5])}). "
            "Posted rows never vanish upstream, so the input looks stale or "
            "truncated: run the fetch first (./run.py runs it for you) or check "
            f"{input_path}. Nothing was audited, written, or pushed. If the "
            "removal is genuinely intentional, delete the rows from the "
            "categorized store by hand, then re-run."
        )

    memory = MerchantMemory(memory_path) if memory_path else None
    llm = None if (no_llm or defer_llm) else CategoryLLM(debug=debug)

    # Manual edit intents (Stage 3): resolved up front so covered rows can skip the audit;
    # replayed over the FULL store after assembly. ``None`` edits_path disables the stage.
    manual_index = load_index(edits_path) if edits_path is not None else None

    # Capture the source hash of each row to audit BEFORE transform mutates it (a correction
    # overwrites the category in place); stamp it back on afterwards for next run's diff.
    hashes = {tid: source_hash(rec) for tid, rec in delta.to_process.items()}

    # Count selection BEFORE transform: a corrected row's confidence becomes the CORRECTED
    # sentinel, which would otherwise drop it from a post-hoc count. Rows covered by a
    # manual intent are counted separately — they skip the audit (and its LLM cost).
    n_covered = (sum(1 for r in delta.to_process.values()
                     if manual_index.match(r) is not None)
                 if manual_index is not None else 0)
    n_selected = sum(1 for r in delta.to_process.values()
                     if should_process(r, levels)
                     and (manual_index is None or manual_index.match(r) is None))

    # Charges come from the whole input, not just this run's delta, and prefer the prior
    # store's copy so a charge corrected earlier passes its corrected category on.
    refunds = RefundIndex({tid: prior.get(tid, rec) for tid, rec in input_store.items()})
    _, changes, flags = transform(delta.to_process, levels=levels, memory=memory, llm=llm,
                                  manual=manual_index, refunds=refunds)
    for tid, rec in delta.to_process.items():
        if tid in prior and same_purchase(prior[tid], rec):
            carry_claude_review(prior[tid], rec)

    # Stamp each processed row's source hash — UNLESS the LLM stage was requested but
    # didn't actually run (Ollama down / crashed): stamping then would mark the rows as
    # fully audited and silently skip LLM review forever. The sentinel forces a re-audit
    # next run. An explicit --no-llm run stamps normally (rules-only was deliberate);
    # --llm-defer stamps the SAME sentinel on purpose — rules now, LLM on whichever
    # future run has Ollama (the scheduled-server / desktop-LLM split).
    llm_skipped = llm is not None and not llm.ran_ok
    llm_pending = llm_skipped or defer_llm
    if llm_skipped:
        print("  ⚠ LLM stage did not run — rows from this run will be re-audited "
              "(with the LLM) on the next run.")
    elif defer_llm:
        print("  LLM deferred (--llm-defer) — rows from this run stay pending and "
              "will be audited by the next LLM-enabled run.")
    for tid, rec in delta.to_process.items():
        rec[SOURCE_HASH_FIELD] = HASH_PENDING_LLM if llm_pending else hashes[tid]

    # Reassemble the full store: carried-over audited rows + freshly audited rows. Rows that
    # vanished upstream are in neither, so they're dropped; dedupe_supersede then drops any
    # pending row a posted row superseded within this same store.
    store = persister.dedupe_supersede({**delta.carryover, **delta.to_process})

    # Stage 3 — replay the manual edit intents over the FULL store (highest authority;
    # idempotent), so human edicts survive --full re-audits and upstream row changes.
    manual_summary = (apply_manual_edits(store, manual_index)
                      if manual_index is not None else None)
    n_auto = len(changes)
    if manual_summary is not None:
        changes = changes + manual_summary["applied"]

    # Audit-recency stamping, once every stage has spoken: processed rows are rebuilt from
    # RAW input, so the stages re-stamp them even when they reproduce last run's result
    # (e.g. --full with unchanged rules). That is NOT new work: if the final content matches
    # the prior store's copy, inherit the prior stamp — otherwise a stale machine's no-op
    # re-runs would outrank the other machine's real work in the adopt-time resolver.
    reproduced = set()
    for tid, rec in delta.to_process.items():
        prev = prior.get(tid)
        if prev is not None and audit_content_equal(rec, prev):
            reproduced.add(tid)
            rec["category_audited_at"] = prev.get("category_audited_at")
        if not rec.get("category_audited_at"):
            stamp_audited_at(rec)
    changes = [change for change in changes if change["transaction_id"] not in reproduced]

    n_flagged = save_outputs(store, out_jsonl=out_jsonl, out_csv=out_csv, flags_csv=flags_csv)
    write_category_log(log_path, changes)

    print(f"  Audited {n_selected} row(s); auto-applied {n_auto}; "
          f"flagged {len(flags)} new this run.")
    if (manual_index is not None and manual_summary is not None
            and (len(manual_index) or manual_summary["reverted"])):
        ms = manual_summary
        print(f"  Manual edits: {len(manual_index)} intent(s) → applied "
              f"{len(ms['applied'])}, already satisfied {ms['already']}, reverted "
              f"{len(ms['reverted'])} (revoked); skipped the audit on {n_covered} "
              f"covered row(s).")
        if ms["orphans"]:
            print(f"  Manual edits: {len(ms['orphans'])} transaction-scope intent(s) "
                  f"point at rows no longer in the store (inert): "
                  f"{', '.join(ms['orphans'][:5])}")
    print(f"  Wrote {out_jsonl} ({len(store)} rows)")
    print(f"  Wrote {out_csv}")
    print(f"  Wrote {flags_csv} ({n_flagged} row(s) pending review)")
    if changes:
        print(f"  Logged {len(changes)} change(s) → {log_path}")
    if delta.removed:
        where = "local + Drive stores" if do_drive else "local store"
        print(f"  Pruned {len(delta.removed)} row(s) gone upstream "
              f"(hard-deleted or settled pending) from the {where}.")
    if n_flagged:
        print(f"  {n_flagged} row(s) pending review — see {flags_csv}, or run --review.")

    if do_drive:
        push_outputs(out_jsonl, out_csv, flags_csv, edits_path)
