"""The personal overlay on ``config``'s rule tables, read from the data root.

Personal / local-merchant rules (e.g. a neighborhood co-op) reveal where you live and aren't
useful to anyone else, so they never go in this repo. Optional JSON at
``<data_root>/plaid_category_transformer/config/personal_rules.json``::

    {"pos_prefix": [["COT*XYZ", ["TRAVEL", "TRAVEL_FLIGHTS"], "auto"]],
     "website":    [["example.com", ["GENERAL_MERCHANDISE",
                      "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES"], "flag"]],
     "keyword":    [["main street co-op",
                     ["FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"], "auto"]]}

No file means no overlay. A bad file or entry is reported and ignored: a typo must neither
stop the pipeline nor switch rules off unnoticed.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import issues
from .pfc_taxonomy import is_valid

TABLES = ("pos_prefix", "website", "keyword")
TRUST_LEVELS = ("auto", "flag")

Rule = tuple[str, tuple[str, str], str]


def rules_path(data_root: Path) -> Path:
    return data_root / "plaid_category_transformer" / "config" / "personal_rules.json"


def _rule(entry) -> Rule:
    """One validated rule. Raises ValueError saying what is wrong with the entry."""
    try:
        pattern, (primary, detailed), trust = entry
    except (TypeError, ValueError):
        raise ValueError("expected [pattern, [primary, detailed], trust]") from None
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError("the pattern is empty")
    if not is_valid(primary, detailed):
        raise ValueError(f"{primary}/{detailed} is not a valid category pair")
    if trust not in TRUST_LEVELS:
        raise ValueError(f"trust {trust!r} is neither auto nor flag")
    return pattern.strip().lower(), (primary, detailed), trust


def load_personal_rules(path: Path) -> dict[str, list[Rule]]:
    def warn(problem) -> None:
        issues.report(f"Your own rules: {path}: {problem} — ignored")

    rules: dict[str, list[Rule]] = {table: [] for table in TABLES}
    if not path.is_file():
        return rules
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
    except (OSError, ValueError) as e:
        warn(e)
        return rules
    for table in sorted(set(data) - set(TABLES)):
        warn(f"unknown table {table!r}")
    for table in TABLES:
        entries = data.get(table) or []
        if not isinstance(entries, list):
            warn(f"{table} is not a list")
            continue
        for number, entry in enumerate(entries, 1):
            try:
                rules[table].append(_rule(entry))
            except ValueError as e:
                warn(f"{table} rule {number}: {e}")
    return rules
