"""Orchestrates the INGEST stage: load -> dedupe -> drop-settled -> normalize.

Returns CanonicalTransaction[] plus QC counts. No taxonomy, no enrichment —
those are ANALYZE concerns. This is the extractable seam (PLAN.md §2).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable

from models import CanonicalTransaction
from .load import load_sources
from .dedupe import dedupe_by_id, drop_removed_pending, drop_settled_pending
from .normalize import normalize


@dataclass
class IngestResult:
    transactions: list[CanonicalTransaction]
    qc: dict = field(default_factory=dict)


def ingest(paths: Iterable[str],
           overlay: Callable[[list[dict]], None] | None = None,
           live_ids: set[str] | None = None) -> IngestResult:
    """`overlay`, when given, mutates the surviving raw records before they are
    normalized — the hook the analyzer uses to replay manual-edit intents the
    categorized store has not caught up with yet."""
    bad_lines: list[None] = []
    raw = load_sources(paths, on_bad_line=lambda: bad_lines.append(None))
    n_loaded = len(raw)

    deduped, n_dupes = dedupe_by_id(raw)
    kept, n_settled = drop_settled_pending(deduped)
    kept, n_removed = drop_removed_pending(kept, live_ids)
    if overlay is not None:
        overlay(kept)
    txns = normalize(kept)

    n_pending = sum(1 for t in txns if t.pending)
    qc = {
        "n_loaded": n_loaded,
        "n_unreadable_lines": len(bad_lines),
        "n_duplicate_ids_dropped": n_dupes,
        "n_settled_pending_dropped": n_settled,
        "n_removed_pending_dropped": n_removed,
        "n_transactions": len(txns),
        "n_pending_remaining": n_pending,
    }
    return IngestResult(transactions=txns, qc=qc)
