"""Rows typed into a Sheet by hand, kept in step with the adjustments imported from them."""
from __future__ import annotations

from collections import Counter, defaultdict

import budget_edits

from sheet_merge.model import (IMPORT_AS, TRANSACTION_ID, Counts, Index, clean, is_warning, parse_date,
                               parse_money)


def _adjustment_key(chosen: dict) -> tuple:
    return (chosen.get("date"), chosen.get("amount"), chosen.get("description"),
            chosen.get("budget_category"), chosen.get("person") or "")


def _hand_typed(row: dict) -> dict | None:
    """A sheet row as an adjustment's ``set`` block, or None when a part is missing."""
    amount = parse_money(row.get("Debit Less Credit"))
    day = parse_date(row.get("Date"))
    description = clean(row.get("Description"))
    category = clean(row.get("Category"))
    if not (amount and day and description and category):
        return None
    return {"date": day, "amount": amount, "description": description,
            "budget_category": category, "person": clean(row.get("Source"))}


def wanted_adjustments(edits: list[dict], index: Index, raw: dict[str, dict], known: set[str],
                        conflicts: list[dict], counts: Counts, original: dict,
                        ) -> tuple[dict[str, list[tuple[str, dict]]], set[str]]:
    """``{file_id: [(title, set block)]}`` for the usable hand-typed rows, and the sheets
    holding one that could not be read, whose adjustments must not be revoked meanwhile."""
    wanted: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    unreadable = set()
    for edit in edits:
        row = edit.get("after") or {}
        sheet = edit.get("sheet") or {}
        file_id, title = sheet.get("file_id") or "", sheet.get("title") or ""
        if is_warning(row):
            counts["skipped_warning"] += 1
            continue
        if not file_id:
            counts.skip("skipped_unmatched", title, row)
            continue
        copied_id = clean(row.get(TRANSACTION_ID))
        if copied_id and ((file_id, copied_id) in index.rows or copied_id in raw):
            # Splitting a charge by copying its row: the bank transaction still counts in
            # full, so importing the copy would count part of it twice.
            counts.skip("skipped_copied_row", title, row)
            continue
        chosen = _hand_typed(row)
        if chosen is None:
            unreadable.add(file_id)
            counts.skip("skipped_incomplete" if parse_money(row.get("Debit Less Credit"))
                        else "skipped_no_amount", title, row)
            continue
        row_id = "added:" + "|".join(str(chosen[part]) for part in
                                     ("date", "amount", "description", "budget_category"))
        if (file_id, row_id, IMPORT_AS) in original:
            chosen["budget_category"] = original[(file_id, row_id, IMPORT_AS)]
            if chosen["budget_category"]:
                wanted[file_id].append((title, chosen))
            continue
        if chosen["budget_category"] not in known:
            unreadable.add(file_id)
            counts["skipped_unknown_category"] += 1
            conflicts.append({"kind": "unknown_category", "file_id": file_id, "title": title,
                              "row_id": row_id, "field": "category",
                              "value": chosen["budget_category"],
                              "row": {"date": clean(row.get("Date")),
                                      "amount": clean(row.get("Debit Less Credit")),
                                      "description": chosen["description"]}})
            continue
        wanted[file_id].append((title, chosen))
    return wanted, unreadable


def reconcile_adjustments(wanted: dict[str, list[tuple[str, dict]]], unreadable: set[str],
                           imported: list[dict], heads: dict[str, list[dict]], index: Index,
                           intents: list[dict], counts: dict[str, int]) -> dict[str, dict]:
    """Append what the sheets hold and the log does not, revoke the reverse. Rows are
    counted, not just compared: two identical rows are two adjustments. Returns the revoked
    adjustments by id."""
    leftover: dict[tuple, list[dict]] = defaultdict(list)
    for entry in imported:
        key = (entry["intent"]["sheet"]["file_id"], *_adjustment_key(entry["intent"]["set"]))
        leftover[key].append(entry)
    for entries in leftover.values():
        entries.sort(key=lambda entry: entry["live"])

    matched: Counter = Counter()
    for file_id, rows in wanted.items():
        for title, chosen in rows:
            key = (file_id, *_adjustment_key(chosen))
            matched[key] += 1
            if leftover[key]:
                leftover[key].pop()
                continue
            intent = budget_edits.build_adjustment(
                day=chosen["date"], description=chosen["description"],
                category=chosen["budget_category"], amount=chosen["amount"],
                person=chosen["person"], source="sheet")
            intent["sheet"] = {"file_id": file_id, "title": title}
            intents.append(intent)
            counts["adjustments"] += 1

    shown: Counter = Counter()
    for file_id, head in heads.items():
        for row in head:
            typed = _hand_typed(row)
            if typed and (file_id, clean(row.get(TRANSACTION_ID))) not in index.rows:
                shown[(file_id, *_adjustment_key(typed))] += 1

    revoked = {}
    for key, entries in leftover.items():
        file_id = key[0]
        if file_id in unreadable or file_id not in heads:
            continue
        gone = [entry["intent"] for entry in entries if entry["live"]]
        for adjustment in gone[max(0, shown[key] - matched[key]):]:
            intents.append(budget_edits.build_sheet_revoke(adjustment))
            revoked[adjustment["id"]] = adjustment
            counts["adjustments_revoked"] += 1
    return revoked


def deletion_blocked(index: Index, file_id: str, txn: str, raw: dict[str, dict],
                      shown: dict[tuple[str, str], str]) -> bool:
    row_id = index.row_id_in(file_id, txn)
    row = index.rows.get((file_id, row_id))
    if row is not None and row.pending:
        return True
    key = shown.get((file_id, row_id), txn)
    record = raw.get(key) or raw.get(txn) or raw.get(row_id)
    return record is None or bool(record.get("pending"))
