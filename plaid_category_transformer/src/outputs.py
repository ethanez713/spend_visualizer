"""What a run or session leaves on disk: the categorized store, its CSV, the review worklist
and the change log."""
from __future__ import annotations

import json
import os

import persister

from .schema import COLUMNS, FLAG_COLUMNS, flag_row_fn, row_fn


def save_outputs(store: dict[str, dict], *, out_jsonl: str, out_csv: str, flags_csv: str) -> int:
    """Write the store and everything derived from it. Returns the count pending review."""
    persister.save_jsonl(out_jsonl, store)
    persister.derive_csv(store, out_csv, COLUMNS, row_fn=row_fn)
    return write_flags_file(flags_csv, store)


def write_category_log(path: str, changes: list[dict]) -> None:
    """Append one JSONL line per change to ``.secrets/category_log.jsonl`` (0600)."""
    if not changes:
        return
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for entry in changes:
            f.write(json.dumps(entry) + "\n")
    try:
        os.chmod(path, 0o600)  # financial data — owner-only
    except OSError:
        pass


def write_flags_file(path: str, store: dict[str, dict]) -> int:
    """Write the dedicated worklist CSV of EVERY row pending review. Returns the count.

    Cumulative, not per-run: it lists every record in ``store`` whose
    ``category_review_flag`` is still set — carried-over flags from past runs plus any
    raised this run — so it is a complete to-do list for bulk corrections (open it in a
    spreadsheet, or adjudicate via ``--review``). A run that clears the last flag rewrites
    the file with just a header. Goes under ``data/`` (committed; formula-injection guarded).
    """
    flagged = {tid: rec for tid, rec in store.items()
               if rec.get("category_review_flag") == "1"}
    persister.derive_csv(flagged, path, FLAG_COLUMNS, row_fn=flag_row_fn)
    return len(flagged)
