"""What the merge reads and returns: manifest rows, sheet cells and the plan."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

EXCLUDED = "EXCLUDED"
WARNING = "⚠"
PENDING_NOTE = "PENDING"
REVOKE = "revoke"
TRANSACTION_ID = "ID"

# Base fields that record a household decision instead of a cell's agreed value.
ROW_GONE = "row_gone"
IMPORT_AS = "import_as"

KINDS = (
    "pulled",
    "pushed",
    "agreed",
    "conflicts",
    "settled",
    "adjustments",
    "adjustments_revoked",
    "skipped_warning",
    "skipped_unmatched",
    "skipped_ambiguous",
    "skipped_pending_delete",
    "skipped_unknown_category",
    "skipped_cross_sheet",
    "skipped_no_amount",
    "skipped_incomplete",
    "skipped_missing_record",
    "skipped_unconfirmed",
    "skipped_copied_row",
    "skipped_unsupported_field",
    "skipped_cleared_note",
)

DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y")


@dataclass
class SyncPlan:
    intents: list[dict]
    outbox: list[dict]
    conflicts: list[dict]
    base: list[dict]
    counts: dict[str, int]
    # Row facts the listing prints. Not written anywhere.
    rows: list[dict] = field(default_factory=list)
    # Base as this run received it. The listing's "before" is this, or the
    # upload when a field was never stored. ``base`` is the base to save.
    prior: list[dict] = field(default_factory=list)
    # Edits the sync cannot carry over, one per row and reason (``Counts.skip``).
    problems: list[dict] = field(default_factory=list)
    # The adjustments this plan revokes, by id, for the listing.
    revoked: dict[str, dict] = field(default_factory=dict)


@dataclass
class _Row:
    file_id: str
    title: str
    row_id: str
    ledger: dict
    pending: bool


@dataclass
class Cell:
    file_id: str
    title: str
    row_id: str
    txn: str
    uploaded: str
    ledger: dict
    in_manifest: bool
    changed: dict = field(default_factory=dict)
    after: dict | None = None
    sheet_rows: int = 0


class Index:
    """Manifest rows keyed by sheet, plus which transaction each row shows."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], _Row] = {}
        # txn -> (file_id, row_id, order). Later assignments win, so a silent
        # successor points at its predecessor's row until a real row replaces it.
        self.by_txn: dict[str, tuple[str, str, int]] = {}
        self._n = 0

    def _tick(self) -> int:
        self._n += 1
        return self._n

    def add_row(self, file_id: str, title: str, row: dict) -> None:
        ledger = row.get("ledger") or {}
        if is_warning(ledger):
            return
        txn = row.get("transaction_id")
        if not txn:
            return
        self.rows[(file_id, txn)] = _Row(file_id, title, txn, dict(ledger), bool(row.get("pending")))
        self.by_txn[txn] = (file_id, txn, self._tick())

    def add_silent(self, entry: dict) -> None:
        settled, predecessor = entry.get("transaction_id"), entry.get("replaces")
        if not settled or not predecessor:
            return
        loc = self.by_txn.get(predecessor)
        if loc:
            self.by_txn[settled] = (loc[0], loc[1], self._tick())

    def row_id_in(self, file_id: str, txn: str) -> str:
        if (file_id, txn) in self.rows:
            return txn
        loc = self.by_txn.get(txn)
        if loc and loc[0] == file_id:
            return loc[1]
        return txn

    def is_latest(self, txn: str, file_id: str, row_id: str) -> bool:
        loc = self.by_txn.get(txn)
        return loc is not None and loc[0] == file_id and loc[1] == row_id

    def shown(self) -> dict[tuple[str, str], str]:
        """The transaction a sheet row currently stands for (latest alias wins)."""
        best: dict[tuple[str, str], tuple[int, str]] = {}
        for txn, (file_id, row_id, order) in self.by_txn.items():
            key = (file_id, row_id)
            if key not in best or order >= best[key][0]:
                best[key] = (order, txn)
        return {key: txn for key, (_, txn) in best.items()}


def clean(value) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text[:1] == "'":
        text = text[1:].strip()
    return text


def app_values(override: dict | None) -> dict[str, str | None]:
    """Category and note the household has decided, or None where it has no opinion.

    An exclusion is the sentinel. A note with no category edit is not an exclusion,
    and a computed budget category is not an opinion — callers pass ``overrides_for``
    only.
    """
    if not override:
        return {"category": None, "note": None}
    category = None
    if override.get("edit"):
        chosen = override.get("category")
        category = clean(chosen) if isinstance(chosen, str) and clean(chosen) else EXCLUDED
    note = override.get("note")
    note = clean(note) if isinstance(note, str) and clean(note) else None
    return {"category": category, "note": note}


def is_warning(row: dict | None) -> bool:
    return clean((row or {}).get("Note")).startswith(WARNING)


def parse_money(value) -> float | None:
    """Ledger money → a float. Positive is money out, matching Debit Less Credit."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number != number:  # NaN
            return None
        return round(number, 2)
    text = clean(value).replace("$", "").replace(",", "").strip()
    if not text or text.lower() in {"nan", "n/a", "--"}:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    try:
        amount = round(float(text), 2)
    except ValueError:
        return None
    return -abs(amount) if negative else amount


def parse_date(value) -> str | None:
    text = clean(value)
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def index_manifest(manifest: list[dict]) -> Index:
    index = Index()
    for record in manifest:
        file_id = record.get("file_id")
        if not file_id:
            continue
        title = record.get("title") or ""
        for row in record.get("rows") or []:
            if isinstance(row, dict):
                index.add_row(file_id, title, row)
        for entry in record.get("silent") or []:
            if isinstance(entry, dict):
                index.add_silent(entry)
    return index


class Counts(dict):
    """How many of each kind, and which rows the skipped ones are."""

    def __init__(self) -> None:
        super().__init__({kind: 0 for kind in KINDS})
        self.problems: list[dict] = []

    def skip(self, kind: str, title: str, ledger: dict | None) -> None:
        self[kind] += 1
        ledger = ledger or {}
        self.problems.append({
            "kind": kind, "title": title, "date": clean(ledger.get("Date")),
            "amount": clean(ledger.get("Debit Less Credit")),
            "description": clean(ledger.get("Description"))})
