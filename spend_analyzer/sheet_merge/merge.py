"""Decide each cell against its base value: copy one side across, or report a conflict."""
from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence, Set as AbstractSet

import budget_edits

from sheet_merge.adjustments import deletion_blocked, reconcile_adjustments, wanted_adjustments
from sheet_merge.conflicts import sheet_values
from sheet_merge.model import (EXCLUDED, IMPORT_AS, PENDING_NOTE, ROW_GONE, TRANSACTION_ID, WARNING, Cell,
                               Counts, Index, SyncPlan, app_values, clean, index_manifest, is_warning, parse_date,
                               parse_money)


_UNSUPPORTED_FIELDS = ("Date", "Debit Less Credit", "Source")

# A Sheet cleared by accident looks like a household that deleted every row on purpose.
_MASS_DELETION_ROWS = 5
_MASS_DELETION_SHARE = 0.5


def _sheet_note(before: dict | None, after: dict | None) -> str:
    """The note a sheet row carries: Note, else Annotation, else a renamed description.

    ``PENDING`` and notes that start with the warning mark are the pipeline's, not
    the household's, so they do not count.
    """
    before = before or {}
    after = after or {}
    note = clean(after.get("Note"))
    if not note or note == PENDING_NOTE or note.startswith(WARNING):
        note = ""
    if note:
        return note
    annotation = clean(after.get("Annotation"))
    if annotation.startswith(WARNING):
        annotation = ""
    if annotation:
        return annotation
    described = clean(after.get("Description"))
    if described != clean(before.get("Description")) and (described or clean(before.get("Description"))):
        return f"Sheet description: {described}"
    return ""


def _changed_fields(edit: dict) -> dict[str, str]:
    """Fields this mined edit actually moves. Anything else still says what was uploaded."""
    types = set(edit.get("edit_types") or [])
    before = edit.get("before") or {}
    after = edit.get("after") or {}
    changed: dict[str, str] = {}
    if "row_deleted" in types:
        changed["category"] = EXCLUDED
        return changed
    if after and clean(after.get("Category")) != clean(before.get("Category")):
        changed["category"] = clean(after.get("Category"))
    if after:
        note = _sheet_note(before, after)
        if note != _sheet_note(before, before):
            changed["note"] = note
    return changed


def _decide(base: str, sheet: str, opinion: str | None) -> tuple[str, str | None]:
    app = base if opinion is None else opinion
    sheet_changed = sheet != base
    app_changed = app != base
    if not sheet_changed and not app_changed:
        return "same", None
    if sheet_changed and not app_changed:
        return "pull", sheet
    if app_changed and not sheet_changed:
        return "push", app
    if sheet == app:
        return "agree", sheet
    return "conflict", None


def _record_for(raw: dict[str, dict], cell: Cell) -> dict | None:
    for key in (cell.txn, cell.row_id):
        if key in raw:
            return raw[key]
    return None


def _intent(record: dict, field: str, value: str, cell: Cell) -> dict:
    if field == "category":
        if value == EXCLUDED:
            intent = budget_edits.build_edit(record, scope="transaction", exclude=True, source="sheet")
        else:
            intent = budget_edits.build_edit(record, scope="transaction", category=value, source="sheet")
    else:
        intent = budget_edits.build_edit(record, scope="transaction", note=value, source="sheet")
    intent["sheet"] = {"file_id": cell.file_id, "title": cell.title}
    return intent


def _outbox(cell: Cell, field: str, value: str) -> dict:
    ledger = dict(cell.after) if cell.after else dict(cell.ledger)
    line = {"file_id": cell.file_id, "title": cell.title, "row_id": cell.row_id, "ledger": ledger}
    if field == "category" and value == EXCLUDED:
        line["action"] = "delete_row"
    elif field == "category":
        line["action"] = "set_category"
        line["value"] = value
    else:
        line["action"] = "set_note"
        line["value"] = value
    return line


def _observed(cell: Cell, field: str) -> str:
    if field in cell.changed:
        return cell.changed[field]
    if field == "category":
        return cell.uploaded
    return _sheet_note(cell.ledger, cell.ledger)


def _display_row(cell: Cell) -> dict:
    """What the listing prints for one sheet row: the row as it looks now, and
    the uploaded category the before-value falls back to."""
    ledger = cell.after if cell.after else cell.ledger
    return {"file_id": cell.file_id, "title": cell.title, "row_id": cell.row_id,
            "txn": cell.txn, "date": clean(ledger.get("Date")),
            "amount": clean(ledger.get("Debit Less Credit")),
            "description": clean(ledger.get("Description")),
            "category": cell.uploaded, "note": ""}


def _base_rows(base: dict[tuple[str, str, str], str]) -> list[dict]:
    return [{"file_id": file_id, "row_id": row_id, "field": name, "value": value}
            for (file_id, row_id, name), value in sorted(base.items())]


def _rows_possibly_edited(edit: dict, index: Index) -> set[tuple[str, str]]:
    """Every sheet row a skipped edit could be about."""
    file_id = edit["sheet"]["file_id"]
    upstream = edit.get("upstream") or {}
    named = {txn for txn in (upstream.get("transaction_id"),
                             *(upstream.get("candidate_transaction_ids") or [])) if txn}
    if named:
        return {(file_id, index.row_id_in(file_id, txn)) for txn in named}
    before = edit.get("before") or {}
    fingerprint = (parse_date(before.get("Date")), parse_money(before.get("Debit Less Credit")))
    return {key for key, row in index.rows.items() if key[0] == file_id and fingerprint ==
            (parse_date(row.ledger.get("Date")), parse_money(row.ledger.get("Debit Less Credit")))}


def _usable_edits(edits: list[dict], index: Index, raw: dict[str, dict],
                  shown: dict[tuple[str, str], str],
                  counts: Counts) -> tuple[list[dict], set[tuple[str, str]]]:
    """The edits the merge can act on, and the rows whose edit was skipped: what those show
    is unknown, so neither side of them may be written."""
    usable = []
    frozen: set[tuple[str, str]] = set()
    for edit in edits:
        types = set(edit.get("edit_types") or [])
        sheet = edit.get("sheet") or {}
        file_id, title = sheet.get("file_id"), sheet.get("title") or ""
        row = edit.get("before") or edit.get("after")
        if not file_id:
            counts.skip("skipped_unmatched", title, row)
            continue
        # A warning row is one the pipeline uploaded (the baseline note carries the
        # mark). A household note that starts with the mark is ignored later, as a note.
        if is_warning(edit.get("before")):
            counts["skipped_warning"] += 1
            continue
        upstream = edit.get("upstream") or {}
        txn = upstream.get("transaction_id")
        if upstream.get("ambiguous"):
            counts.skip("skipped_ambiguous", title, row)
            frozen |= _rows_possibly_edited(edit, index)
            continue
        if not upstream.get("matched") or not txn:
            counts.skip("skipped_unmatched", title, row)
            frozen |= _rows_possibly_edited(edit, index)
            continue
        row_id = index.row_id_in(file_id, txn)
        manifest_row = index.rows.get((file_id, row_id))
        if manifest_row is not None and is_warning(manifest_row.ledger):
            counts["skipped_warning"] += 1
            continue
        if "row_deleted" in types and deletion_blocked(index, file_id, txn, raw, shown):
            counts.skip("skipped_pending_delete", title, row)
            frozen.add((file_id, row_id))
            continue
        before, after = edit.get("before") or {}, edit.get("after") or {}
        if after and any(clean(before.get(name)) != clean(after.get(name))
                         for name in _UNSUPPORTED_FIELDS):
            counts.skip("skipped_unsupported_field", title, row)
        usable.append(edit)
    return usable, frozen


def _head_categories(heads: dict[str, list[dict]]) -> dict[str, dict[str, str]]:
    """``{file_id: {row_id: category}}`` for the sheets whose snapshot names its rows."""
    found: dict[str, dict[str, str]] = {}
    for file_id, rows in heads.items():
        if any(TRANSACTION_ID in row for row in rows):
            by_id = found.setdefault(file_id, {})
            for row in rows:
                by_id.setdefault(clean(row.get(TRANSACTION_ID)), clean(row.get("Category")))
    return found


def _sheet_category(cell: Cell, base_val: str, heads: dict[str, dict[str, str]]) -> str | None:
    """The category the sheet shows, or None when nothing on hand can confirm it."""
    if "category" in cell.changed:
        return cell.changed["category"]
    if cell.file_id in heads:
        return heads[cell.file_id].get(cell.row_id)
    return cell.uploaded if base_val == cell.uploaded else None


def _seed_cells(index: Index, shown: dict[tuple[str, str], str]) -> dict[tuple[str, str], Cell]:
    cells = {}
    for key, row in index.rows.items():
        cells[key] = Cell(
            file_id=row.file_id, title=row.title, row_id=row.row_id,
            txn=shown.get(key, row.row_id), uploaded=clean(row.ledger.get("Category")),
            ledger=dict(row.ledger), in_manifest=True)
    return cells


def _overlay_edits(cells: dict[tuple[str, str], Cell], edits: list[dict],
                   index: Index, shown: dict[tuple[str, str], str]) -> None:
    for edit in edits:
        sheet = edit["sheet"]
        file_id = sheet["file_id"]
        txn = edit["upstream"]["transaction_id"]
        row_id = index.row_id_in(file_id, txn)
        key = (file_id, row_id)
        changed = _changed_fields(edit)
        after = edit.get("after") if isinstance(edit.get("after"), dict) else None
        cell = cells.get(key)
        if cell is None:
            before = edit.get("before") or {}
            cells[key] = Cell(
                file_id=file_id, title=sheet.get("title") or "", row_id=row_id,
                txn=shown.get(key, txn), uploaded=clean(before.get("Category")),
                ledger=dict(before), in_manifest=False, changed=changed, after=after,
                sheet_rows=sheet.get("baseline_rows") or 0)
            continue
        cell.sheet_rows = sheet.get("baseline_rows") or 0
        cell.changed.update(changed)
        if after is not None:
            cell.after = after
        if not cell.title:
            cell.title = sheet.get("title") or ""


def _remember_decisions(settled: Sequence[tuple[dict, str | None]], cells: dict[tuple[str, str], Cell],
                        original: dict, counts: Counts) -> None:
    """Take what each settled conflict's Sheets show as dealt with, so that only a later
    change to them is news. A Sheet that changed since the decision is weighed afresh."""
    for conflict, chosen in settled:
        name = conflict["field"]
        for value in sheet_values(conflict):
            key = (value["file_id"], value["row_id"])
            if value["row_id"].startswith("added:"):
                original[(*key, IMPORT_AS)] = chosen or ""
                continue
            cell = cells.get(key)
            if cell is None or _observed(cell, name) != value["value"]:
                continue
            original[(*key, name)] = value["value"]
            if value["value"] == EXCLUDED:
                original[(*key, ROW_GONE)] = "accepted"
        counts["settled"] += 1


def _hold_mass_deletions(cells: dict[tuple[str, str], Cell], original: dict,
                         conflicts: list[dict]) -> set[tuple[str, str, str]]:
    by_sheet: dict[str, list[Cell]] = defaultdict(list)
    for cell in cells.values():
        by_sheet[cell.file_id].append(cell)
    held = set()
    for file_id, group in by_sheet.items():
        fresh = [cell for cell in group if cell.changed.get("category") == EXCLUDED
                 and original.get((file_id, cell.row_id, "category")) != EXCLUDED]
        total = max(len(group), *(cell.sheet_rows for cell in group))
        if len(fresh) < _MASS_DELETION_ROWS or len(fresh) <= total * _MASS_DELETION_SHARE:
            continue
        held |= {(file_id, cell.row_id, "category") for cell in fresh}
        conflicts.append({
            "kind": "mass_deletion", "file_id": file_id, "title": fresh[0].title, "row_id": "",
            "field": "category", "total": total,
            "values": [{"file_id": file_id, "title": cell.title, "row_id": cell.row_id,
                        "value": EXCLUDED} for cell in sorted(fresh, key=lambda cell: cell.row_id)]})
    return held


def _speaks(cell: Cell, name: str, original: dict, gone: AbstractSet[str]) -> bool:
    """Whether a Sheet's value still has to be weighed. One it already agreed on, or that the
    household settled, is not news, and an untouched row in a deleted Sheet says nothing."""
    if cell.file_id in gone and name not in cell.changed:
        return False
    return original.get((cell.file_id, cell.row_id, name)) != _observed(cell, name)


def _cross_sheet(cells: dict[tuple[str, str], Cell], conflicts: list[dict], counts: Counts,
                 original: dict, held: set[tuple[str, str, str]],
                 gone: AbstractSet[str]) -> set[tuple[str, str, str]]:
    """One transaction, two sheets, two values: import neither."""
    grouped: dict[str, list[Cell]] = defaultdict(list)
    for cell in cells.values():
        grouped[cell.txn].append(cell)
    blocked = set()
    for txn, group in grouped.items():
        if len({cell.file_id for cell in group}) < 2:
            continue
        for name in ("category", "note"):
            speaking = [cell for cell in group if (cell.file_id, cell.row_id, name) not in held
                        and _speaks(cell, name, original, gone)]
            if any(cell.file_id in gone for cell in speaking):
                # The remaining Sheet's untouched row does not contradict an edit whose own
                # Sheet is gone: it only shows what was uploaded.
                speaking = [cell for cell in speaking if name in cell.changed]
            observed = {cell.file_id: (cell, _observed(cell, name)) for cell in speaking}
            if len({value for _, value in observed.values()}) < 2:
                continue
            values = [{"file_id": cell.file_id, "title": cell.title, "row_id": cell.row_id,
                       "value": value}
                      for _, (cell, value) in sorted(observed.items())]
            conflicts.append({"kind": "cross_sheet", "row_id": txn, "field": name, "values": values})
            counts["skipped_cross_sheet"] += 1
            blocked |= {(cell.file_id, cell.row_id, name) for cell in speaking}
    return blocked


def _restore(base: dict, original: dict, key: tuple[str, str, str]) -> None:
    if key in original:
        base[key] = original[key]
    else:
        base.pop(key, None)


def _merge(cells: dict[tuple[str, str], Cell], *, index: Index, raw: dict[str, dict],
           frozen: set[tuple[str, str]], heads: dict[str, dict[str, str]], overrides: dict[str, dict], known: set[str], base: dict, original: dict,
           blocked: set[tuple[str, str, str]], intents: list[dict], outbox: list[dict],
           conflicts: list[dict], counts: Counts, gone: AbstractSet[str]) -> None:
    pulled: set[tuple[str, str, str]] = set()
    for key in sorted(cells):
        if key in frozen:
            continue
        cell = cells[key]
        opinion = app_values(overrides.get(cell.txn))
        for name in ("category", "note"):
            field_key = (cell.file_id, cell.row_id, name)
            if field_key in blocked:
                continue
            uploaded = cell.uploaded if name == "category" else ""
            base_val = original.get(field_key, uploaded)
            sheet_val = (_sheet_category(cell, base_val, heads) if name == "category"
                         else cell.changed.get(name, uploaded))
            if sheet_val is None:
                counts.skip("skipped_unconfirmed", cell.title, cell.ledger)
                continue
            if name == "category" and sheet_val != EXCLUDED:
                base.pop((cell.file_id, cell.row_id, ROW_GONE), None)
            if (name == "category" and sheet_val not in (uploaded, base_val, EXCLUDED)
                    and sheet_val not in known):
                counts["skipped_unknown_category"] += 1
                conflicts.append({"kind": "unknown_category", "file_id": cell.file_id,
                                  "title": cell.title, "row_id": cell.row_id,
                                  "field": "category", "value": sheet_val})
                continue
            action, agreed = _decide(base_val, sheet_val, opinion[name])
            if action == "same":
                continue
            if action == "push" and cell.file_id in gone:
                continue  # agreed once, and the app moved on: no Sheet is left to write
            if action == "push" and sheet_val == EXCLUDED:
                if (cell.file_id, cell.row_id, ROW_GONE) in original:
                    continue
                action = "conflict"  # the row is gone from the sheet, so there is no cell to write
            if action == "conflict":
                conflicts.append({"kind": "value_conflict", "file_id": cell.file_id,
                                  "title": cell.title, "row_id": cell.row_id, "field": name,
                                  "base": base_val, "sheet": sheet_val, "app": opinion[name]})
                continue
            if action == "agree":
                base[field_key] = agreed
                counts["agreed"] += 1
                continue
            if action == "pull":
                # build_edit cannot record an empty note, and there is no "clear note"
                # intent. Leave the previous note where it is.
                if name == "note" and not agreed:
                    counts.skip("skipped_cleared_note", cell.title, cell.ledger)
                    continue
                assert agreed is not None
                marker = (cell.txn, name, agreed)
                if marker in pulled:
                    base[field_key] = agreed
                    continue
                record = _record_for(raw, cell)
                if record is None:
                    counts.skip("skipped_missing_record", cell.title, cell.ledger)
                    continue
                base[field_key] = agreed
                try:
                    intents.append(_intent(record, name, agreed, cell))
                except ValueError:
                    _restore(base, original, field_key)
                    counts.skip("skipped_incomplete", cell.title, cell.ledger)
                    continue
                pulled.add(marker)
                counts["pulled"] += 1
                continue
            if action != "push":
                continue
            if not cell.in_manifest or not index.is_latest(cell.txn, cell.file_id, cell.row_id):
                continue
            # Leave base. The next mine shows the write if it landed (then the
            # two sides agree); if it did not, the sheet still shows the upload
            # and this push is planned again.
            assert agreed is not None
            outbox.append(_outbox(cell, name, agreed))
            counts["pushed"] += 1


def plan(edits: list[dict], manifest: list[dict], base_rows: list[dict],
         raw_records, overrides: dict[str, dict], known_categories, *,
         heads: dict[str, list[dict]] | None = None, imported: Sequence[dict] = (),
         gone: AbstractSet[str] = frozenset(),
         settled: Sequence[tuple[dict, str | None]] = ()) -> SyncPlan:
    """Three-way merge. Pure: every input is a value, nothing is read or written.

    ``raw_records`` is ``{transaction_id: raw record}`` (or a list of those records).
    ``overrides`` is the ``budget_edits.overrides_for`` map. ``known_categories`` is
    the budget vocabulary; a Sheet category outside it is reported, not imported.
    ``heads`` is ``read_heads`` and ``imported`` is ``budget_edits.sheet_adjustments``.
    ``gone`` names the deleted Sheets, whose edits still count and still conflict.
    ``settled`` pairs each conflict the household decided with the value it chose.
    """
    heads = heads or {}
    if isinstance(raw_records, dict):
        raw = raw_records
    else:
        raw = {record["transaction_id"]: record for record in raw_records
               if isinstance(record, dict) and record.get("transaction_id")}
    known = {clean(name) for name in known_categories if clean(name)}
    original = {(row["file_id"], row["row_id"], row["field"]): row["value"]
                for row in base_rows
                if row.get("file_id") and row.get("row_id") and row.get("field")}
    prior = _base_rows(original)
    counts = Counts()
    intents: list[dict] = []
    conflicts: list[dict] = []
    outbox: list[dict] = []

    index = index_manifest(manifest)
    shown = index.shown()
    added: list[dict] = []
    changed: list[dict] = []
    for edit in edits:
        (added if "row_added" in (edit.get("edit_types") or []) else changed).append(edit)
    usable, frozen = _usable_edits(changed, index, raw, shown, counts)
    cells = _seed_cells(index, shown)
    _overlay_edits(cells, usable, index, shown)
    _remember_decisions(settled, cells, original, counts)
    base = dict(original)
    wanted, unreadable = wanted_adjustments(added, index, raw, known, conflicts, counts, original)
    revoked = reconcile_adjustments(wanted, unreadable, list(imported), heads, index,
                                     intents, counts)
    held = _hold_mass_deletions(cells, original, conflicts)
    blocked = held | _cross_sheet(cells, conflicts, counts, original, held, gone)
    _merge(cells, index=index, raw=raw, frozen=frozen, heads=_head_categories(heads),
           overrides=overrides, known=known, base=base, original=original, blocked=blocked,
           intents=intents, outbox=outbox, conflicts=conflicts, counts=counts, gone=gone)

    outbox.sort(key=lambda line: (line["file_id"], line["row_id"], line["action"], line.get("value", "")))
    conflicts.sort(key=lambda line: (line.get("kind", ""), line.get("file_id", ""),
                                    line.get("row_id", ""), line.get("field", ""),
                                    json.dumps(line.get("values"), sort_keys=True, default=str)))
    counts["conflicts"] = len(conflicts)
    return SyncPlan(intents=intents, outbox=outbox, conflicts=conflicts,
                    base=_base_rows(base), counts=counts,
                    rows=[_display_row(cells[key]) for key in sorted(cells)],
                    prior=prior, revoked=revoked, problems=counts.problems)
