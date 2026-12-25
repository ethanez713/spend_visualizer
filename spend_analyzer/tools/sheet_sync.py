#!/usr/bin/env python3
"""Sync household edits in uploaded Google Sheets with budget-edit intents.

Reads ``sheet_edits/`` (the mined ``edits.jsonl`` and the CSV snapshots beside it),
``sheet_exports/manifest.jsonl`` and ``sheet_sync/base.jsonl`` under the data root, merges
them by the rules in ``sheet_merge``, and writes intents, ``sheet_sync/outbox.jsonl`` and
``sheet_sync/conflicts.jsonl``, which the analyzer's Data issues page settles
(``sheet_conflicts``). No network and no model calls. A file that is damaged, or missing
although it once existed, stops the sync before it writes anything.

The first run, when ``sheet_sync/base.jsonl`` does not exist yet, only prints
the listing. Pass ``--accept-backfill`` to apply it and create that file.
Later runs are ordinary, and the flag then changes nothing.

Usage:
    python -m tools.sheet_sync [--data-root D] [--dry-run] [--accept-backfill]
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import budget_edits  # noqa: E402
import budget_table  # noqa: E402
import data_issues  # noqa: E402
import manual_edits  # noqa: E402
from config_io import data_root, load_app_config, load_budget  # noqa: E402
from ingest.load import load_sources  # noqa: E402
from private_files import write_private  # noqa: E402
from sheet_conflicts import DamagedFile, dumps, raised, read_jsonl, settled  # noqa: E402
from sheet_merge.conflicts import describe  # noqa: E402
from sheet_merge.merge import plan  # noqa: E402
from sheet_merge.model import SyncPlan, clean, is_warning  # noqa: E402
from sheet_merge.report import format_plan, plural  # noqa: E402


class DataStop(Exception):
    """The files on hand cannot be trusted, so nothing may be written from them."""


def _snapshots(directory: Path, which: str) -> set[str]:
    return {path.name.removesuffix(f".{which}.csv") for path in directory.glob(f"*.{which}.csv")}


def check_files(root: Path) -> None:
    """Stop when a file this sync has relied on is gone: read as empty, a lost file would look
    like a household that undid every edit. Damaged ones stop it as they are read."""
    edits = root / "sheet_edits" / "edits.jsonl"
    manifest = root / "sheet_exports" / "manifest.jsonl"
    synced_before = bool(read_jsonl(root / "sheet_sync" / "base.jsonl"))
    mined_before = bool(_snapshots(root / "sheet_edits" / "snapshots", "head"))
    lost = []
    if not edits.is_file() and (synced_before or mined_before):
        lost.append(f"{edits} is missing. The converter's mine_edits.py rebuilds it.")
    for path in (manifest, intent_path(root)):
        if synced_before and not path.is_file():
            lost.append(f"{path} is missing. Restore it from the data repo's history.")
    problem = manual_edits.status()
    if problem is not None:
        lost.append(f"The app's own edits cannot be read: {problem}")
    if lost:
        raise DataStop(" ".join(lost))


def check_intents(log: Path) -> None:
    if log.is_file():
        read_jsonl(log)


def _report_gaps(root: Path, edits: list[dict]) -> None:
    listing = root / "sheet_edits" / "drive_sheets.json"
    if edits and _drive_listing(root) is None:
        data_issues.report(f"{listing} is {'damaged' if listing.is_file() else 'missing'}, so a "
                           "deleted Sheet cannot be told from one that exists until the Sheets "
                           "are read again.")
    snapshots = root / "sheet_edits" / "snapshots"
    for file_id in sorted(_snapshots(snapshots, "head") - _snapshots(snapshots, "baseline")):
        data_issues.report(f"The saved upload of Sheet {file_id} is missing, so its current rows "
                           "cannot be checked.")
    history = root / "sheet_sync"
    if not (history / "base.jsonl").is_file() and (history / "conflicts.jsonl").is_file():
        data_issues.report(f"{history / 'base.jsonl'} is missing: the record of what the Sheets "
                           "and the app last agreed on. Restore it from the data repo's history, "
                           "or accept a fresh start as described above.")


def read_heads(directory: Path) -> dict[str, list[dict]]:
    """``{file_id: rows}`` from the miner's snapshots: what each sheet showed when it was
    mined. Columns come from the uploaded snapshot, because a household may delete the
    header row from the sheet itself."""
    heads = {}
    for path in sorted(directory.glob("*.head.csv")):
        file_id = path.name.removesuffix(".head.csv")
        uploaded = path.with_name(f"{file_id}.baseline.csv")
        if not uploaded.is_file():
            continue
        with open(uploaded, newline="", encoding="utf-8") as handle:
            columns = [name.strip() for name in next(csv.reader(handle), [])]
        with open(path, newline="", encoding="utf-8") as handle:
            rows = [[cell.strip() for cell in row] for row in csv.reader(handle)]
        heads[file_id] = [dict(zip(columns, row)) for row in rows
                          if any(row) and row[:4] != columns[:4]]
    return heads


def _drive_listing(root: Path) -> set[str] | None:
    try:
        return set(json.loads((root / "sheet_edits" / "drive_sheets.json").read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def deleted_sheets(root: Path, *sources: list[dict]) -> set[str]:
    """Sheets on file that Drive did not list at the last mine; none when it left no list."""
    listing = _drive_listing(root)
    if listing is None:
        return set()
    known = {file_id for rows in sources for row in rows
             if (file_id := row.get("file_id") or (row.get("sheet") or {}).get("file_id"))}
    return known - listing


def _write_if_changed(path: Path, text: str) -> None:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    write_private(path, text)


def intent_path(root: Path) -> Path:
    return root / "plaid_category_transformer" / "data" / "manual_edits.jsonl"


def resolve_root(override: Path | None) -> Path:
    if override is not None:
        return Path(override).expanduser()
    return data_root()


def load_raw_records(root: Path) -> dict[str, dict]:
    """Archive rows with the live intent log replayed, the way ``raw_index`` loads them."""
    paths = []
    for entry in load_app_config().archive_paths:
        path = Path(entry).expanduser()
        if not path.is_absolute():
            path = (root / entry).resolve()
        paths.append(str(path))
    records = load_sources(paths)
    if manual_edits.status() is None:
        manual_edits.overlay(records, str(intent_path(root)))
    return {record["transaction_id"]: record for record in records if record.get("transaction_id")}


def categories_for(root: Path, manifest: list[dict], overrides: dict[str, dict]) -> list[str]:
    """Budget vocabulary plus categories the sheets and the household already use."""
    budget = load_budget(root / "spend_analyzer" / "config" / "budget.yaml")
    present = set()
    for record in manifest:
        for row in record.get("rows") or []:
            ledger = (row or {}).get("ledger") or {}
            if is_warning(ledger):
                continue
            category = clean(ledger.get("Category"))
            if category:
                present.add(category)
    for override in overrides.values():
        chosen = override.get("category")
        if isinstance(chosen, str) and clean(chosen):
            present.add(clean(chosen))
    return budget_table.known_categories(budget, present)


# Printed after a first-run preview. The pipeline keeps going either way.
BACKFILL_HINT = (
    "Review the listing above and run `python -m tools.sheet_sync --accept-backfill` "
    "from spend_analyzer to apply it."
)


def execute(root: Path, *, dry_run: bool = False, accept_backfill: bool = False) -> SyncPlan:
    root = Path(root)
    check_files(root)
    base_path = root / "sheet_sync" / "base.jsonl"
    # No base file means no sync has run. Applying now would import every edit
    # already in the sheets, so hold for review unless the household accepts it.
    first_run = not base_path.is_file()
    edits = read_jsonl(root / "sheet_edits" / "edits.jsonl")
    manifest = read_jsonl(root / "sheet_exports" / "manifest.jsonl")
    base_rows = read_jsonl(base_path)
    log = intent_path(root)
    check_intents(log)
    raw = load_raw_records(root)
    if base_rows and not raw:
        raise DataStop("The transaction archive is empty.")
    overrides = budget_edits.overrides_for(list(raw.values()), str(log))
    gone = deleted_sheets(root, edits, manifest)
    result = plan(edits, manifest, base_rows, raw, overrides,
                  categories_for(root, manifest, overrides),
                  heads=read_heads(root / "sheet_edits" / "snapshots"),
                  imported=budget_edits.sheet_adjustments(str(log)), gone=gone,
                  settled=settled(root))
    result.conflicts = describe(result.conflicts, rows=result.rows, overrides=overrides, gone=gone,
                                prior=raised(root), now=datetime.now().isoformat(timespec="seconds"))
    if dry_run or (first_run and not accept_backfill):
        print(format_plan(result, dry_run=True), end="")
        if first_run and not accept_backfill:
            print(BACKFILL_HINT)
            _report_gaps(root, edits)
            data_issues.report("Sheet edits are not reaching the app yet: the first import waits "
                               "for your review (tools.sheet_sync --accept-backfill).")
        return result
    if result.intents:
        log.parent.mkdir(parents=True, exist_ok=True)
        budget_edits.append_edits(result.intents, str(log))
    if not log.is_file():
        write_private(log, "")  # its absence later means it was lost (``check_files``)
    directory = root / "sheet_sync"
    _write_if_changed(directory / "base.jsonl", dumps(result.base))
    _write_if_changed(directory / "outbox.jsonl", dumps(result.outbox))
    _write_if_changed(directory / "conflicts.jsonl", dumps(result.conflicts))
    _write_if_changed(directory / "problems.jsonl", dumps(result.problems))
    print(format_plan(result), end="")
    _report_gaps(root, edits)
    if result.conflicts:
        data_issues.report(f"{plural(len(result.conflicts), 'conflict')} between the Sheets and the "
                           "app to settle, on the analyzer's Data issues page. Nothing was "
                           "changed on either side.", on_page=True)
    if result.problems:
        data_issues.report(f"{plural(len(result.problems), 'Sheet edit')} could not be carried over; "
                           "the analyzer's Data issues page says why.", on_page=True)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync Google Sheet edits with budget-edit intents.")
    parser.add_argument("--data-root", type=Path, default=None,
                        help="data root (default: the same resolution config_io uses)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the merge and write nothing")
    parser.add_argument("--accept-backfill", action="store_true",
                        help="apply the first run, importing every edit already in the sheets")
    args = parser.parse_args(argv)
    try:
        execute(resolve_root(args.data_root), dry_run=args.dry_run,
                accept_backfill=args.accept_backfill)
    except (DataStop, DamagedFile) as stop:
        data_issues.report(f"The Sheet sync stopped and changed nothing. {stop}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
