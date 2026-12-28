"""How the household likes the app to open and count: view defaults and monthly goals set in
the app. Goals set here sit on top of ``budget.yaml``, by the year they start in, so an
earlier year keeps the goals it had.
"""
from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import streamlit as st

from config_io import COMPLETE_MONTHS, DATA_ROOT, MONTHS_WITH_DATA, Budget
from periods import CUSTOM, DEFAULT_PRESET, PRESETS
from private_files import write_private

DATA_DIR = Path(os.environ.get("SPEND_ANALYZER_DATA_DIR", DATA_ROOT / "spend_analyzer" / "data"))
STORE = DATA_DIR / "settings.json"
_KEY = "_settings"

LAST_MONTH, AVERAGE_MONTH, LAST_YEAR = "last_month", "average", "last_year"
# Setting name -> the values it can hold. The first is what applies when nothing is saved.
CHOICES: dict[str, list] = {
    "opens_on": ["Month", "Spending", "Budget", "Merchants", "Cash flow", "Review"],
    "period": [DEFAULT_PRESET, *(p for p in PRESETS if p not in (DEFAULT_PRESET, CUSTOM))],
    "compare": [LAST_MONTH, AVERAGE_MONTH, LAST_YEAR],
    "averaging": [None, COMPLETE_MONTHS, MONTHS_WITH_DATA],
    "cents": [False, True],
    "trailing": [None, 3, 6, 12],
}


def _read() -> dict:
    try:
        data = json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _readable() -> bool:
    try:
        return isinstance(json.loads(STORE.read_text(encoding="utf-8")), dict)
    except (OSError, ValueError):
        return False


def _all() -> dict:
    if _KEY not in st.session_state:
        st.session_state[_KEY] = _read()
    return st.session_state[_KEY]


def get(name: str):
    value = _all().get(name)
    return value if value in CHOICES[name] else CHOICES[name][0]


def save(name: str, value) -> None:
    # Read again first: the other person may have saved a setting since this session began.
    st.session_state[_KEY] = {**_read(), name: value}
    try:
        if STORE.is_file() and not _readable():
            STORE.replace(STORE.with_name(STORE.name + ".damaged"))
        write_private(STORE, json.dumps(st.session_state[_KEY], indent=2, sort_keys=True))
    except OSError as e:
        st.toast(f"The setting is not saved: {e}")


def goals() -> dict[int, dict[str, float | None]]:
    """``{year it starts in: {category: monthly goal}}``, malformed entries left out. None
    means the category has no goal from that year on."""
    stored = _all().get("goals")
    out: dict[int, dict[str, float | None]] = {}
    for year, chosen in (stored.items() if isinstance(stored, dict) else ()):
        if str(year).isdigit() and isinstance(chosen, dict):
            out[int(year)] = {str(c): None if g is None else float(g) for c, g in chosen.items()
                              if g is None or (isinstance(g, (int, float)) and not isinstance(g, bool) and g >= 0)}
    return out


def save_goals(changed: dict[str, float | None], year: int) -> None:
    stored = {str(y): dict(chosen) for y, chosen in goals().items()}
    stored[str(year)] = {**stored.get(str(year), {}), **changed}
    save("goals", stored)


class HouseholdBudget(Budget):
    """The budget file with the goals set in the app on top, from their year on."""
    app_goals: dict[int, dict[str, float | None]]

    def goal(self, category: str, year: int | None = None) -> float | None:
        for start in sorted(self.app_goals, reverse=True):
            if (year is None or start <= year) and category in self.app_goals[start]:
                return self.app_goals[start][category]
        return super().goal(category, year)

    def goal_categories(self) -> list[str]:
        own = [c for chosen in self.app_goals.values() for c in chosen]
        return list(dict.fromkeys([*super().goal_categories(), *own]))


def apply_to(budget: Budget) -> Budget:
    averaging = get("averaging") or budget.averaging
    chosen = goals()
    if not chosen:
        return replace(budget, averaging=averaging)
    out = HouseholdBudget(**{**vars(budget), "averaging": averaging})
    out.app_goals = chosen
    return out
