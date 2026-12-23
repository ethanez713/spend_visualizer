"""The commands that work on an already categorized store: a person reviewing or editing it,
and the Claude audit's export and apply."""
from __future__ import annotations

import os
import sys

import persister

from .claude_audit import apply_verdicts, export_bundle, load_verdicts
from .drive import adopt_drive_head, conflict_log_path, push_outputs
from .manual import apply_manual_edits, load_index, run_edit_session
from .outputs import save_outputs, write_category_log
from .review import DEFAULT_REVIEW_LOG, run_review, write_review_log
from .rules import MerchantMemory


def review_run(*, out_jsonl: str, out_csv: str, flags_csv: str,
               memory_path: str | None, do_drive: bool = True,
               force_push: bool = False, edits_path: str | None = None) -> None:
    """Adjudicate the flags in an already-categorized store, then re-persist it.

    Re-persists locally AND (unless ``--no-drive``) pushes new Drive revisions, so a
    review session keeps local and remote in lock-step. The Drive head is adopted
    first (before any human effort is spent), same as ``run``: the flags being
    adjudicated should be the freshest copy, and the push at the end must not
    clobber the other machine's work.
    """
    if not os.path.isfile(out_jsonl):
        sys.exit(f"ERROR: no categorized store to review at {out_jsonl}\n"
                 "Run the audit first (categorize.py) to produce flagged rows.")
    store = persister.load_jsonl(out_jsonl)
    if do_drive:
        store = adopt_drive_head(store, edits_path=edits_path, force_push=force_push,
                                 conflict_log=conflict_log_path(out_jsonl))
    memory = MerchantMemory(memory_path) if memory_path else None

    summary = run_review(store, memory)
    if summary["accepted"] or summary["repicked"] or summary["rejected"]:
        if memory is not None:
            memory.save()
        n_flagged = save_outputs(store, out_jsonl=out_jsonl, out_csv=out_csv,
                                 flags_csv=flags_csv)
        write_review_log(DEFAULT_REVIEW_LOG, summary["log"])
        print(f"  Updated {out_jsonl}, {out_csv}, and {flags_csv} "
              f"({n_flagged} row(s) still pending).")
        if do_drive:
            push_outputs(out_jsonl, out_csv, flags_csv, edits_path)


def edit_run(*, out_jsonl: str, out_csv: str, flags_csv: str, log_path: str,
             edits_path: str, do_drive: bool = True, force_push: bool = False) -> None:
    """Capture manual edit intents interactively, then replay them into the store.

    The session only APPENDS to the intent log; afterwards the full log is replayed
    over the store (same stage as a normal run), so the new edits land immediately —
    and, being intents, they re-apply on every future run too. Re-persists and pushes
    Drive revisions exactly like a review session, behind the same head adoption.
    """
    if not os.path.isfile(out_jsonl):
        sys.exit(f"ERROR: no categorized store to edit at {out_jsonl}\n"
                 "Run the audit first (categorize.py).")
    store = persister.load_jsonl(out_jsonl)
    if do_drive:
        store = adopt_drive_head(store, edits_path=edits_path, force_push=force_push,
                                 conflict_log=conflict_log_path(out_jsonl))

    n_new = run_edit_session(store, edits_path)
    index = load_index(edits_path)
    summary = apply_manual_edits(store, index)

    if not (n_new or summary["applied"] or summary["reverted"] or summary["dismissed"]):
        print("No changes — store left untouched.")
        return
    n_flagged = save_outputs(store, out_jsonl=out_jsonl, out_csv=out_csv,
                             flags_csv=flags_csv)
    write_category_log(log_path, summary["applied"])
    print(f"  Replayed {len(index)} intent(s): applied {len(summary['applied'])}, "
          f"already satisfied {summary['already']}, reverted {len(summary['reverted'])}.")
    print(f"  Updated {out_jsonl}, {out_csv}, and {flags_csv} "
          f"({n_flagged} row(s) pending review).")
    if do_drive:
        push_outputs(out_jsonl, out_csv, flags_csv, edits_path)


def claude_export_run(*, out_jsonl: str, queue_path: str, scan_path: str,
                      memory_path: str | None = None, full: bool = False) -> None:
    """Export one ritual's inputs locally (no Drive, no network): the review queue (rows
    Claude hasn't seen) AND the deterministic store-wide scan, read together in one pass.

    Read-only over the categorized store + merchant memory; writes only the 0600 scratch
    files in .secrets. The matching ``--claude-apply`` is where verdicts land.
    """
    if not os.path.isfile(out_jsonl):
        sys.exit(f"ERROR: no categorized store to export at {out_jsonl}\n"
                 "Run the audit first (categorize.py).")
    store = persister.load_jsonl(out_jsonl)
    memory = (MerchantMemory(memory_path, read_only=True)
              if memory_path and os.path.isfile(memory_path) else None)
    for p in (queue_path, scan_path):
        os.makedirs(os.path.dirname(os.path.abspath(p)), mode=0o700, exist_ok=True)
    n, scan = export_bundle(store, queue_path, scan_path, memory=memory, full=full)
    for p in (queue_path, scan_path):
        try:
            os.chmod(p, 0o600)  # financial data — owner-only
        except OSError:
            pass
    sweep_hits = {k: len(v) for k, v in scan.items() if v}
    print(f"  Claude audit: {n} row(s) to review → {queue_path}")
    print(f"  Claude audit: store-wide scan → {scan_path}"
          + (f"  (flagged: {sweep_hits})" if sweep_hits else "  (no sweep findings)"))
    if n == 0 and not sweep_hits:
        print(f"  Nothing to review and a clean scan — every posted row already carries a "
              f"claude_audited_at stamp. Use --full to re-export all {len(store)} row(s).")
        return
    print('  Next: have Claude read BOTH files in one pass and write verdicts (one JSON per '
          'line: {"transaction_id":…, "verdict":"flag"|"ok", "primary":…, "detailed":…, '
          '"reason":…}), then run --claude-apply.')


def claude_apply_run(*, out_jsonl: str, out_csv: str, flags_csv: str, verdicts_path: str,
                     edits_path: str | None = None, do_drive: bool = True,
                     force_push: bool = False) -> None:
    """Apply Claude's verdicts as review flags, then re-persist (and push Drive).

    Claude is a REVIEWER: each verdict either raises an ordinary ``category_review_*`` flag
    (``source="claude"``) for the human to adjudicate via ``--review``, or just records that
    Claude looked (``claude_audited_at``). Mirrors ``review_run``: the Drive head is adopted
    first (two-writer safety), and the push at the end keeps local and remote in lock-step.
    """
    if not os.path.isfile(out_jsonl):
        sys.exit(f"ERROR: no categorized store to audit at {out_jsonl}\n"
                 "Run the audit first (categorize.py).")
    if not os.path.isfile(verdicts_path):
        sys.exit(f"ERROR: no Claude verdicts at {verdicts_path}\n"
                 "Produce them from --claude-export output first.")
    store = persister.load_jsonl(out_jsonl)
    if do_drive:
        store = adopt_drive_head(store, edits_path=edits_path, force_push=force_push,
                                 conflict_log=conflict_log_path(out_jsonl))

    verdicts, bad_lines = load_verdicts(verdicts_path)
    summary = apply_verdicts(store, verdicts)
    n_reviewed = summary["flagged"] + summary["ok"]
    if n_reviewed:
        n_flagged = save_outputs(store, out_jsonl=out_jsonl, out_csv=out_csv,
                                 flags_csv=flags_csv)
        print(f"  Claude audit: reviewed {n_reviewed} row(s) — flagged {summary['flagged']} "
              f"new, cleared {summary['ok']} as ok. {n_flagged} row(s) now pending review "
              f"(adjudicate with --review).")
        # Applied again, these would re-raise flags a person has since rejected.
        os.replace(verdicts_path, f"{verdicts_path}.applied")
    else:
        print("  Claude audit: no recognised verdicts — store left untouched.")
    if bad_lines:
        print(f"  ⚠ {bad_lines} line(s) of {verdicts_path} were not a JSON object; skipped.")
    if summary["invalid"]:
        print(f"  ⚠ {len(summary['invalid'])} verdict(s) were neither ok nor a flag with a "
              f"known category; skipped: {', '.join(str(t) for t in summary['invalid'][:5])}")
    if summary["unknown"]:
        print(f"  ⚠ {len(summary['unknown'])} verdict(s) referenced rows not in the store: "
              f"{', '.join(str(t) for t in summary['unknown'][:5])}")
    if n_reviewed and do_drive:
        push_outputs(out_jsonl, out_csv, flags_csv, edits_path)
