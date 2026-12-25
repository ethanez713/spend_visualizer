"""Command line of ``categorize.py``."""
from __future__ import annotations

import argparse
import os
import sys

from .config import LLM_ENABLED_BY_DEFAULT
from .manual import DEFAULT_EDITS
from .paths import DATA_DIR, DATA_ROOT, SECRETS_DIR
from .rules import DEFAULT_MEMORY
from .run_lock import hold_run_lock
from .schema import PROCESS_CONFIDENCE, VALID_CONFIDENCE_LEVELS
from .sessions import claude_apply_run, claude_export_run, edit_run, review_run
from .transformer import run

DEFAULT_INPUT = str(DATA_ROOT / "transactions" / "data" / "transactions.jsonl")
DEFAULT_OUT_JSONL = str(DATA_DIR / "transactions_categorized.jsonl")
DEFAULT_OUT_CSV = str(DATA_DIR / "transactions_categorized.csv")
DEFAULT_FLAGS_CSV = str(DATA_DIR / "flagged_for_review.csv")
DEFAULT_LOG = os.path.join(SECRETS_DIR, "category_log.jsonl")
# Claude-ritual scratch files (local-only, gitignored, 0600): the queue Claude reads and
# the verdicts it writes back. Financial data — kept in .secrets, never the data root.
DEFAULT_CLAUDE_QUEUE = os.path.join(SECRETS_DIR, "claude_audit_queue.jsonl")
DEFAULT_CLAUDE_SCAN = os.path.join(SECRETS_DIR, "claude_audit_scan.json")
DEFAULT_CLAUDE_VERDICTS = os.path.join(SECRETS_DIR, "claude_audit_verdicts.jsonl")


def _resolve_llm_mode(*, llm: bool, no_llm: bool, llm_defer: bool,
                      default_on: bool = LLM_ENABLED_BY_DEFAULT) -> tuple[bool, bool]:
    """Map the (mutually-exclusive) CLI flags + config default to ``(no_llm, defer_llm)``.

    The local LLM reviewer is OFF by default (``config.LLM_ENABLED_BY_DEFAULT``) — the 7B
    was too noisy (LLM_ASSESSMENT.md). Deterministic rules + the sign guard run regardless;
    the strong review is the out-of-band Claude ritual. ``--llm`` turns it on, ``--llm-defer``
    runs rules-only now but keeps rows pending for a later ``--llm`` run, ``--no-llm`` is the
    explicit off (== default). No flag → the config default.
    """
    if llm_defer:
        return False, True
    if llm:
        return False, False
    if no_llm:
        return True, False
    return (not default_on), False


def main():
    ap = argparse.ArgumentParser(
        description="Audit & re-categorize Plaid transactions (all confidence levels by "
                    "default) within Plaid's PFC taxonomy (mechanical rules + local LLM), "
                    "preserving originals and persisting via persister.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--input", default=DEFAULT_INPUT, metavar="PATH",
                    help="input store: JSONL (persister) or .xz raw store "
                         "(default: <data root>/transactions/data/transactions.jsonl)")
    ap.add_argument("--out-jsonl", default=DEFAULT_OUT_JSONL, metavar="PATH",
                    help="output categorized JSONL (default: under the data root)")
    ap.add_argument("--out-csv", default=DEFAULT_OUT_CSV, metavar="PATH",
                    help="output categorized CSV (default: under the data root)")
    ap.add_argument("--flags-csv", default=DEFAULT_FLAGS_CSV, metavar="PATH",
                    help="dedicated worklist of rows pending review "
                         "(default: under the data root)")
    ap.add_argument("--full", action="store_true",
                    help="re-audit EVERY input row, ignoring the incremental delta "
                         "(use after changing rules/config); still prunes removed rows")
    ap.add_argument("--confidence", default=",".join(sorted(PROCESS_CONFIDENCE)),
                    metavar="LEVELS",
                    help="comma-separated confidence levels to audit "
                         "(default: all — LOW,MEDIUM,HIGH,VERY_HIGH,UNKNOWN)")
    ap.add_argument("--memory", default=DEFAULT_MEMORY, metavar="PATH",
                    help="merchant-memory JSON path (default: .secrets/merchant_memory.json)")
    ap.add_argument("--no-memory", action="store_true",
                    help="disable merchant memory entirely (no reads or writes)")
    llm_group = ap.add_mutually_exclusive_group()
    llm_group.add_argument("--llm", action="store_true",
                           help="enable the local-LLM review stage (OFF by default since the "
                                "7B was too noisy — see LLM_ASSESSMENT.md; the Claude ritual "
                                "is the default strong reviewer)")
    llm_group.add_argument("--no-llm", action="store_true",
                           help="explicitly skip the LLM stage (this is the default now; "
                                "mechanical rules only, rows stamp as fully audited)")
    llm_group.add_argument("--llm-defer", action="store_true",
                           help="rules now, LLM later: skip the LLM stage but stamp rows "
                                "as still pending, so the next --llm run audits them")
    ap.add_argument("--no-drive", action="store_true",
                    help="do not push results to Google Drive (stay fully offline)")
    ap.add_argument("--force-push", action="store_true",
                    help="skip the Drive head adoption: treat the LOCAL categorized "
                         "store (and intent log) as authoritative and overwrite the "
                         "Drive copy (pushed as a new revision; old revisions survive)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--review", action="store_true",
                    help="interactively adjudicate flagged rows in --out-jsonl "
                         "(accept/reject/re-pick); does not re-run the audit")
    mode.add_argument("--edit", action="store_true",
                    help="interactively capture manual category edits (search a row, "
                         "pick a category, transaction- or merchant-scope) as intents "
                         "in --edits, applied immediately and replayed every run")
    ap.add_argument("--edits", default=DEFAULT_EDITS, metavar="PATH",
                    help="manual-edit intents JSONL, replayed as the final stage every "
                         "run (default: <data root>/…/manual_edits.jsonl)")
    mode.add_argument("--claude-export", action="store_true",
                    help="Claude audit ritual: export rows Claude hasn't reviewed to a "
                         "local queue file (no Drive, no network) and exit (use --full to "
                         "re-export every posted row)")
    mode.add_argument("--claude-apply", action="store_true",
                    help="Claude audit ritual: apply a verdicts file as review flags "
                         "(source=claude), then re-persist (and push Drive unless --no-drive)")
    ap.add_argument("--claude-queue", default=DEFAULT_CLAUDE_QUEUE, metavar="PATH",
                    help="review-queue file written by --claude-export (default: .secrets/…)")
    ap.add_argument("--claude-scan", default=DEFAULT_CLAUDE_SCAN, metavar="PATH",
                    help="store-wide scan file written by --claude-export (default: .secrets/…)")
    ap.add_argument("--claude-verdicts", default=DEFAULT_CLAUDE_VERDICTS, metavar="PATH",
                    help="verdicts JSONL read by --claude-apply (default: .secrets/…)")
    ap.add_argument("--log", default=DEFAULT_LOG, metavar="PATH",
                    help="JSONL change log (default: .secrets/category_log.jsonl)")
    ap.add_argument("--debug", action="store_true",
                    help="verbose LLM-stage debug output")
    args = ap.parse_args()

    # Validate --confidence up front (before any subcommand dispatch or filesystem
    # check) so a typo'd level fails loudly instead of silently selecting no rows.
    levels = {lv.strip().upper() for lv in args.confidence.split(",") if lv.strip()}
    unknown = levels - VALID_CONFIDENCE_LEVELS
    if not levels or unknown:
        ap.error("--confidence: "
                 + (f"unknown level(s): {','.join(sorted(unknown))}" if unknown
                    else "no levels given")
                 + f" (valid: {','.join(sorted(VALID_CONFIDENCE_LEVELS))})")

    # A plain run is a step of the pipeline, which already holds the lock.
    if args.edit or args.review or args.claude_apply:
        hold_run_lock(DATA_ROOT)

    if args.edit:
        edit_run(
            out_jsonl=args.out_jsonl,
            out_csv=args.out_csv,
            flags_csv=args.flags_csv,
            log_path=args.log,
            edits_path=args.edits,
            do_drive=not args.no_drive,
            force_push=args.force_push,
        )
        return

    if args.review:
        review_run(
            out_jsonl=args.out_jsonl,
            out_csv=args.out_csv,
            flags_csv=args.flags_csv,
            memory_path=None if args.no_memory else args.memory,
            do_drive=not args.no_drive,
            force_push=args.force_push,
            edits_path=args.edits,
        )
        return

    if args.claude_export:
        claude_export_run(out_jsonl=args.out_jsonl, queue_path=args.claude_queue,
                          scan_path=args.claude_scan,
                          memory_path=None if args.no_memory else args.memory,
                          full=args.full)
        return

    if args.claude_apply:
        claude_apply_run(
            out_jsonl=args.out_jsonl,
            out_csv=args.out_csv,
            flags_csv=args.flags_csv,
            verdicts_path=args.claude_verdicts,
            edits_path=args.edits,
            do_drive=not args.no_drive,
            force_push=args.force_push,
        )
        return

    if not os.path.isfile(args.input):
        sys.exit(f"ERROR: input not found: {args.input}\n"
                 "Run the transactions fetcher / persister first, or pass --input.")

    no_llm, defer_llm = _resolve_llm_mode(llm=args.llm, no_llm=args.no_llm,
                                          llm_defer=args.llm_defer)
    run(
        input_path=args.input,
        out_jsonl=args.out_jsonl,
        out_csv=args.out_csv,
        flags_csv=args.flags_csv,
        log_path=args.log,
        levels=levels,
        memory_path=None if args.no_memory else args.memory,
        do_drive=not args.no_drive,
        no_llm=no_llm,
        debug=args.debug,
        full=args.full,
        force_push=args.force_push,
        edits_path=args.edits,
        defer_llm=defer_llm,
    )
