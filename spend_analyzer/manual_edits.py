"""Bridge to plaid_category_transformer's manual-edit intent log (deliberately coupled).

A category fix made in this UI NEVER edits a record. It is appended as an INTENT to the
transformer's append-only log (``data/manual_edits.jsonl``); the transformer's final
pipeline stage replays every intent on every categorize run, which makes edits sticky —
they survive ``--full`` re-audits, and a merchant-scope intent covers that merchant's
future transactions too.

We import the transformer's own ``src.manual`` / ``src.pfc_taxonomy`` (pure stdlib — no
second venv involved), so intent validation, merchant-name normalization, and the
analysis snapshot format can never drift from the categorizer's. The transformer repo
root comes from ``config/app.yaml → transformer_root``. Intents are built from the RAW
archive record (not the cube row): it carries the merchant entity id, the original
description, and the provenance columns the snapshot needs.
"""
from __future__ import annotations

import functools
import json
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path
from types import ModuleType

from config_io import DATA_ROOT, load_app_config
from ingest.load import load_sources, stat_source


@functools.cache
def _transformer_modules() -> tuple[ModuleType, ModuleType]:
    root = load_app_config().resolved_transformer_root
    if not (Path(root) / "src" / "manual.py").is_file():
        raise FileNotFoundError(
            f"transformer repo not found at {root} "
            "(set config/app.yaml → transformer_root)")
    if root not in sys.path:
        sys.path.append(root)  # append, never insert: don't shadow our own modules
    from src import manual, pfc_taxonomy
    return manual, pfc_taxonomy


def intent_module() -> ModuleType:
    """The transformer's ``src.manual``: builds, appends, reads and matches intents."""
    return _transformer_modules()[0]


def status() -> str | None:
    """None when the bridge is usable, else a short reason to show in the UI."""
    try:
        _transformer_modules()
        return None
    except Exception as e:  # noqa: BLE001 — any failure just disables the feature
        return str(e)


def edits_path() -> str:
    # The transformer's CODE comes from transformer_root, but its DATA (incl. the
    # intent log) lives under the shared external data root.
    return str(DATA_ROOT / "plaid_category_transformer" / "data" / "manual_edits.jsonl")


def taxonomy() -> tuple[list[str], dict[str, list[str]]]:
    """The transformer's vendored PFC menu: (PRIMARY list, {primary: [detailed...]})."""
    _, tax = _transformer_modules()
    return tax.PRIMARY, tax.DETAILED


def build_edit(raw_record: dict, *, scope: str, primary: str, detailed: str,
               note: str = "", source: str = "ui", phrase: str | None = None) -> dict:
    """One category intent. Raises ValueError on bad input. ``phrase`` is the text a
    description-scope intent matches on."""
    manual = intent_module()
    return manual.build_intent(scope=scope, primary=primary, detailed=detailed,
                               record=raw_record, note=note, source=source, phrase=phrase)


def append(intents: list[dict], path: str | None = None) -> None:
    manual = intent_module()
    for intent in intents:
        manual.append_intent(path or edits_path(), intent)


def add_edit(raw_record: dict, *, path: str | None = None, **fields) -> dict:
    """Build and append one category intent (see ``build_edit``)."""
    intent = build_edit(raw_record, **fields)
    append([intent], path)
    return intent


def normalize_phrase(text: str) -> str:
    """A description phrase as the transformer will match it."""
    manual = intent_module()
    return manual.normalize_phrase(text)


def description_matches(records: list[dict], phrase: str) -> list[dict]:
    """The records a description-scope intent with this phrase would cover, by the
    transformer's own matcher. [] for a phrase too short to be a rule."""
    manual = intent_module()
    norm = manual.normalize_phrase(phrase)
    if len(norm) < manual.MIN_PHRASE_CHARS:
        return []
    return [r for r in records if manual.description_matches(r, norm)]


def dismiss(raw_record: dict, *, note: str = "", path: str | None = None,
            source: str = "ui") -> dict:
    """Append an intent rejecting the row's pending suggestion; its category stays."""
    manual = intent_module()
    return manual.append_intent(
        path or edits_path(), manual.build_dismissal(raw_record, note=note, source=source))


def _alias_intent(merchant_id: str, chosen: dict, other: str, note: str, source: str) -> dict:
    if not merchant_id or not other or merchant_id == other:
        raise ValueError("a merchant merge needs two different merchants")
    return {"id": uuid.uuid4().hex[:8], "created_at": datetime.now().isoformat(timespec="seconds"),
            "action": "merchant_alias", "source": source, "match": {"merchant_id": merchant_id},
            "set": chosen, "note": note}


def merge_merchants(absorbed: str, into: str, name: str, *, note: str = "",
                    path: str | None = None, source: str = "ui") -> dict:
    """Group ``absorbed``'s rows under ``into``, shown as ``name``. Raises ValueError on bad input."""
    manual = intent_module()
    return manual.append_intent(path or edits_path(), _alias_intent(
        absorbed, {"into": into, "name": name}, into, note, source))


def mark_merchants_distinct(merchant_id: str, other: str, *, note: str = "",
                            path: str | None = None, source: str = "ui") -> dict:
    """Never suggest this pair again. Raises ValueError on bad input."""
    manual = intent_module()
    return manual.append_intent(path or edits_path(), _alias_intent(
        merchant_id, {"distinct": other}, other, note, source))


def intents(path: str | None = None) -> list[dict]:
    """The currently applicable intents (revokes resolved), in append order."""
    manual = intent_module()
    return manual.resolve_intents(manual.load_intents(path or edits_path()))


def revoke(intent_id: str, *, note: str = "", path: str | None = None) -> dict:
    """Append a tombstone: the row reverts and re-audits on the next categorize run."""
    manual = intent_module()
    return manual.append_intent(
        path or edits_path(), manual.build_revoke(intent_id, note=note, source="ui"))


def overlay(records: list[dict], path: str | None = None) -> None:
    """Replay the live intents over raw records in memory (mutates them).

    The categorized store only reflects an intent after the next categorize run;
    replaying here with the transformer's own code shows the same result at once,
    so an override, a revoke or a review decision is visible as soon as it is
    saved. Fail-soft: without the transformer the records are left as stored.
    """
    if status() is not None:
        return
    manual = intent_module()
    store = {r["transaction_id"]: r for r in records if r.get("transaction_id")}
    manual.apply_manual_edits(store, manual.load_index(path or edits_path()))


def covered_records(items: list[dict], records: list[dict]) -> list[dict]:
    """The records at least one of these intents applies to, by the transformer's matcher."""
    manual = intent_module()
    index = manual.ManualIndex(items)
    return [r for r in records if index.match(r) is not None]


def affected_counts(items: list[dict], records: list[dict] | None = None) -> dict[str, int]:
    """{intent id: how many archive rows it currently covers}.

    Uses the transformer's own ``ManualIndex.match`` over the raw records, so the
    count reflects exactly what replay will touch (txn scope ⇒ 0 or 1; merchant
    scope grows as new transactions arrive). ``records`` defaults to the archive.
    """
    manual = intent_module()
    idx = manual.ManualIndex(items)
    counts = {it["id"]: 0 for it in items}
    if records is None:
        records = list(raw_index().values())
    for rec in records:
        hit = idx.match(rec)
        if hit is not None:
            counts[hit["id"]] += 1
    return counts


def archive_sig() -> tuple:
    """Cache key for anything derived from the archives plus the intent log
    (mtime/size of each): both change what a loaded record says."""
    sig = [edits_sig()]
    for p in load_app_config().resolved_archive_paths:
        try:
            sig.append(stat_source(p).cache_key)
        except FileNotFoundError:
            sig.append((p, 0.0, 0))
    return tuple(sig)


def edits_sig() -> tuple:
    """(name, mtime, size) of the intent log — a cache-key entry."""
    try:
        s = os.stat(edits_path())
        return ("manual_edits.jsonl", s.st_mtime, s.st_size)
    except OSError:
        return ("manual_edits.jsonl", 0.0, 0)


def record_changes(path: str | None = None) -> tuple[str, ...]:
    """The logged decisions that change what a loaded record or its merchant says. Budget
    edits, adjustments and sign-offs are not among them, so a cache keyed on this outlives
    one of those being saved."""
    path = path or edits_path()
    try:
        s = os.stat(path)
    except OSError:
        return ()
    return () if status() is not None else _record_changes(path, s.st_mtime, s.st_size)


@functools.lru_cache(maxsize=4)
def _record_changes(path: str, _mtime: float, _size: int) -> tuple[str, ...]:
    manual = intent_module()
    entries = manual.load_intents(path)
    budget_only = manual.ANALYZER_ACTIONS - {"merchant_alias"}
    ignored = {e.get("id") for e in entries if e.get("action") in budget_only}
    return tuple(json.dumps(e, sort_keys=True) for e in entries
                 if e.get("id") not in ignored and not (e.get("action") == "revoke" and e.get("revokes") in ignored))


def records_sig() -> tuple:
    """Cache key for the raw records: the archives and the decisions that change them."""
    return archive_sig()[1:], record_changes()


def raw_index() -> dict[str, dict]:
    """{transaction_id: raw record} across the configured archives (full Plaid
    rows), with the live intents replayed — what the UI is showing."""
    records = load_sources(load_app_config().resolved_archive_paths)
    overlay(records)
    return {r["transaction_id"]: r for r in records}
