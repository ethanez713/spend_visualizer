"""The listing a sync prints."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

import budget_edits

from sheet_merge.model import DATE_FORMATS, EXCLUDED, KINDS, REVOKE, SyncPlan, clean, parse_date


def format_counts(counts: dict[str, int], *, dry_run: bool = False) -> str:
    """One summary line naming only the counts that are not zero."""
    moved = ", ".join(f"{kind} {counts[kind]}" for kind in KINDS if counts.get(kind))
    return ("dry-run\n" if dry_run else "") + f"sheet sync: {moved or 'nothing to do'}\n"


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


# Why the sync leaves an edit alone. A kind missing here is counted but not a problem.
PROBLEM_WORDS = {
    "skipped_unmatched": "no bank transaction matches this row",
    "skipped_ambiguous": "several bank transactions match this row",
    "skipped_pending_delete": "the row was deleted while its charge was pending, or the charge is gone",
    "skipped_no_amount": "the hand-typed row has no amount",
    "skipped_incomplete": "the row lacks a date, a description or a category",
    "skipped_missing_record": "the transaction is not in the archive",
    "skipped_unconfirmed": "the Sheet's current category for this row could not be confirmed",
    "skipped_copied_row": "a copied bank row would count the charge twice",
    "skipped_unsupported_field": "a changed date, amount or person does not carry over",
    "skipped_cleared_note": "clearing a note does not carry over",
}


def _show_date(value) -> str:
    text = clean(value)
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).strftime("%m/%d/%Y")
        except ValueError:
            continue
    return text


def _money(amount: float) -> str:
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


def _listing_line(date, amount, description, field, change) -> str:
    return f"{date}  {amount}  {description}  {field}  {change}"


def _arrow(before: str, after: str) -> str:
    if before:
        return f"{before} → {after}"
    return f"→ {after}"


def _prior_map(plan: SyncPlan) -> dict[tuple[str, str, str], str]:
    return {(row["file_id"], row["row_id"], row["field"]): row["value"]
            for row in plan.prior
            if row.get("file_id") and row.get("row_id") and row.get("field")}


def _uploaded(facts: dict | None, field: str) -> str:
    if not facts:
        return ""
    if field == "category":
        return facts.get("category") or ""
    return facts.get("note") or ""


def _before(prior: dict, facts: dict | None, field: str) -> str:
    if facts is not None:
        stored = prior.get((facts["file_id"], facts["row_id"], field))
        if stored is not None:
            return stored
    return _uploaded(facts, field)


def _row_by_id(plan: SyncPlan) -> dict[tuple[str, str], dict]:
    return {(row["file_id"], row["row_id"]): row for row in plan.rows}


def _row_by_txn(plan: SyncPlan) -> dict[tuple[str, str], dict]:
    return {(row["file_id"], row["txn"]): row for row in plan.rows}


def _sort_date(value: str) -> str:
    return parse_date(value) or "9999-99-99"


def format_plan(plan: SyncPlan, *, dry_run: bool = False) -> str:
    """The household's review of one plan: intents, outbox lines, and conflicts.

    Grouped by sheet title. Each change is date, amount, description, field,
    then the base or uploaded value and the new value. A conflict names both
    of its values. Counts follow. Nothing is read or written.
    """
    prior = _prior_map(plan)
    by_id = _row_by_id(plan)
    by_txn = _row_by_txn(plan)
    sections: dict[tuple[str, str], list[tuple]] = defaultdict(list)
    cross: list[tuple] = []
    left_out: list[tuple] = []

    def place(file_id: str, title: str, date: str, amount: str, description: str,
              field: str, change: str, *, conflict: bool = False) -> None:
        text = _listing_line(_show_date(date), amount, description, field, change)
        bucket = sections[(title or "(untitled)", file_id or "")]
        bucket.append((_sort_date(date), description, 1 if conflict else 0, field, text))

    for intent in plan.intents:
        sheet = intent.get("sheet") or {}
        file_id = sheet.get("file_id") or ""
        title = sheet.get("title") or ""
        if intent.get("action") in (budget_edits.ADJUST, REVOKE):
            removed = plan.revoked.get(intent.get("revokes") or "")
            chosen = (removed or intent).get("set") or {}
            category = chosen.get("budget_category") or ""
            place(file_id, title, chosen.get("date") or "", _money(float(chosen.get("amount") or 0)),
                  chosen.get("description") or "", "category",
                  _arrow(category, "removed") if removed else _arrow("", category))
            continue
        txn = (intent.get("match") or {}).get("transaction_id") or ""
        facts = by_txn.get((file_id, txn))
        date = (facts or {}).get("date") or ""
        amount = (facts or {}).get("amount") or ""
        description = (facts or {}).get("description") or ""
        chosen = intent.get("set") or {}
        if chosen.get("exclude") is True or chosen.get("budget_category"):
            after = EXCLUDED if chosen.get("exclude") is True else chosen["budget_category"]
            before = _before(prior, facts, "category")
            place(file_id, title, date, amount, description, "category", _arrow(before, after))
        note = (intent.get("note") or "").strip()
        if note:
            before = _before(prior, facts, "note")
            place(file_id, title, date, amount, description, "note", _arrow(before, note))

    for line in plan.outbox:
        ledger = line.get("ledger") or {}
        facts = {"file_id": line.get("file_id") or "", "row_id": line.get("row_id") or "",
                 "category": clean(ledger.get("Category")), "note": ""}
        action = line.get("action")
        if action == "delete_row":
            field, after = "category", EXCLUDED
        elif action == "set_note":
            field, after = "note", line.get("value") or ""
        else:
            field, after = "category", line.get("value") or ""
        before = _before(prior, facts, field)
        place(facts["file_id"], line.get("title") or "", ledger.get("Date") or "",
              clean(ledger.get("Debit Less Credit")), clean(ledger.get("Description")),
              field, _arrow(before, after))

    for conflict in plan.conflicts:
        kind = conflict.get("kind")
        if kind == "mass_deletion":
            rows = len(conflict["values"])
            place(conflict["file_id"], conflict["title"], "", "", "", "category",
                  f"conflict: {rows} of {conflict['total']} rows were deleted at once", conflict=True)
            continue
        if kind == "cross_sheet":
            values = conflict.get("values") or []
            facts = None
            for value in values:
                facts = by_id.get((value.get("file_id"), value.get("row_id")))
                if facts:
                    break
            shown = " ≠ ".join(f"{value.get('title') or value.get('file_id')}: {value.get('value') or ''}"
                               for value in values)
            text = _listing_line(_show_date((facts or {}).get("date") or ""),
                                 (facts or {}).get("amount") or "",
                                 (facts or {}).get("description") or "",
                                 conflict.get("field") or "", f"conflict: {shown}")
            cross.append((_sort_date((facts or {}).get("date") or ""), text))
            continue
        facts = by_id.get((conflict.get("file_id") or "", conflict.get("row_id") or ""),
                          {**(conflict.get("row") or {}), "file_id": "", "row_id": ""})
        field = conflict.get("field") or ""
        if kind == "value_conflict":
            change = f"conflict: sheet {conflict.get('sheet') or ''} ≠ app {conflict.get('app') or ''}"
        else:
            before = _before(prior, facts, field)
            value = conflict.get("value") or ""
            change = (f"conflict: {_arrow(before, value)}" if before
                      else f"conflict: {value}")
        place(conflict.get("file_id") or "", conflict.get("title") or "",
              (facts or {}).get("date") or "", (facts or {}).get("amount") or "",
              (facts or {}).get("description") or "", field, change, conflict=True)

    for problem in plan.problems:
        text = _listing_line(_show_date(problem["date"]), problem["amount"], problem["description"],
                             "not carried over", PROBLEM_WORDS[problem["kind"]])
        left_out.append((_sort_date(problem["date"]), problem["title"], text))

    titles = [title for title, _file in sections]
    chunks = ["dry-run"] if dry_run else []
    for title, file_id in sorted(sections):
        heading = title if titles.count(title) == 1 else f"{title} ({file_id})"
        chunks.append(heading)
        for entry in sorted(sections[(title, file_id)]):
            chunks.append(f"  {entry[-1]}")
    if cross:
        chunks.append("cross-sheet")
        for _sort, text in sorted(cross):
            chunks.append(f"  {text}")
    if left_out:
        chunks.append("left alone")
        for _sort, title, text in sorted(left_out):
            chunks.append(f"  {title}: {text}" if title else f"  {text}")
    body = "\n".join(chunks)
    counts = format_counts(plan.counts, dry_run=False).rstrip("\n")
    if body:
        return body + "\n" + counts + "\n"
    return (("dry-run\n" if dry_run else "") + counts + "\n")
