#!/usr/bin/env python3
"""Sync household edits in uploaded Google Sheets with budget-edit intents.

Reads ``sheet_edits/`` (the mined ``edits.jsonl`` and the CSV snapshots beside it),
``sheet_exports/manifest.jsonl`` and ``sheet_sync/base.jsonl`` under the data root, merges
them by the rules in ``sheet_merge``, and writes intents, ``sheet_sync/outbox.jsonl`` and
``sheet_sync/conflicts.jsonl``. No network and no model calls.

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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import budget_edits  # noqa: E402
import budget_table  # noqa: E402
import manual_edits  # noqa: E402
from config_io import data_root, load_app_config, load_budget  # noqa: E402
from ingest.load import load_sources  # noqa: E402
from private_files import write_private  # noqa: E402
from sheet_merge.merge import plan  # noqa: E402
from sheet_merge.model import SyncPlan, clean, is_warning  # noqa: E402
from sheet_merge.report import format_plan  # noqa: E402


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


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


def deleted_sheets(root: Path, *sources: list[dict]) -> set[str]:
    """Sheets on file that Drive did not list at the last mine; none when it left no list."""
    listing = root / "sheet_edits" / "drive_sheets.json"
    if not listing.is_file():
        return set()
    known = {row.get("file_id") or (row.get("sheet") or {}).get("file_id")
             for rows in sources for row in rows}
    return known - {None} - set(json.loads(listing.read_text(encoding="utf-8")))


def _dumps(rows: list[dict]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)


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
    base_path = root / "sheet_sync" / "base.jsonl"
    # No base file means no sync has run. Applying now would import every edit
    # already in the sheets, so hold for review unless the household accepts it.
    first_run = not base_path.is_file()
    edits = read_jsonl(root / "sheet_edits" / "edits.jsonl")
    manifest = read_jsonl(root / "sheet_exports" / "manifest.jsonl")
    base_rows = read_jsonl(base_path)
    raw = load_raw_records(root)
    log = intent_path(root)
    overrides = {}
    if manual_edits.status() is None:
        overrides = budget_edits.overrides_for(list(raw.values()), str(log))
    imported = budget_edits.sheet_adjustments(str(log)) if manual_edits.status() is None else []
    result = plan(edits, manifest, base_rows, raw, overrides,
                  categories_for(root, manifest, overrides),
                  heads=read_heads(root / "sheet_edits" / "snapshots"), imported=imported,
                  gone=deleted_sheets(root, edits, manifest))
    if dry_run or (first_run and not accept_backfill):
        print(format_plan(result, dry_run=True), end="")
        if first_run and not accept_backfill:
            print(BACKFILL_HINT)
        return result
    if result.intents:
        log.parent.mkdir(parents=True, exist_ok=True)
        budget_edits.append_edits(result.intents, str(log))
    directory = root / "sheet_sync"
    _write_if_changed(directory / "base.jsonl", _dumps(result.base))
    _write_if_changed(directory / "outbox.jsonl", _dumps(result.outbox))
    _write_if_changed(directory / "conflicts.jsonl", _dumps(result.conflicts))
    print(format_plan(result), end="")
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
    execute(resolve_root(args.data_root), dry_run=args.dry_run,
            accept_backfill=args.accept_backfill)
    return 0


if __name__ == "__main__":
    sys.exit(main())
