"""Assemble the cube from configs: ingest -> taxonomy -> enrich -> Cube + QC.

Pure (no Streamlit) so it is unit-testable; app.py wraps build_cube in
st.cache_data keyed on archive + taxonomy file stats.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from config_io import (AppConfig, load_accounts, load_app_config,
                       CONFIG_DIR, DATA_ROOT, PERSONAL_CONFIG_DIR)
import budget_edits
from budget_model import BudgetModel, annotate, load_budget_model
from cube import Cube
import manual_edits
import merchant_merge
from enrich import enrich
from ingest import ingest
from ingest.live import load_live_ids
from taxonomy import load_taxonomy, Taxonomy


MIRROR_CSV = DATA_ROOT / "transactions" / "transactions.csv"


@dataclass
class BuildResult:
    cube: Cube
    df: pd.DataFrame
    qc: dict = field(default_factory=dict)


def _qc(df: pd.DataFrame, taxonomy: Taxonomy, ingest_qc: dict) -> dict:
    qc = dict(ingest_qc)
    if df.empty:
        return qc
    spend_total = float(df["spend"].sum())
    excl = df[df["flow"] == "excluded"]
    other = df[(df["flow"] == "spend") & (df["tier1"] == "Other")]
    unmapped_atoms = sorted(set(df.loc[df["unmapped"], "atom"]))

    qc.update(
        {
            "spend_total": spend_total,
            "income_total": float(df["income"].sum()),
            "net_total": float(df["income"].sum() - spend_total),
            "n_excluded": int(len(excl)),
            "excluded_sum": float(excl["abs_amount"].sum()),
            "unmapped_atoms": unmapped_atoms,
            "n_unmapped_rows": int(df["unmapped"].sum()),
            "pct_spend_other": (float(other["spend"].sum()) / spend_total * 100.0)
            if spend_total else 0.0,
        }
    )
    return qc


def build_cube(
    app: AppConfig | None = None,
    taxonomy_path: str | Path = CONFIG_DIR / "taxonomy.yaml",
    accounts_path: str | Path = PERSONAL_CONFIG_DIR / "accounts.yaml",
    budget_model: BudgetModel | None = None,
    mirror_csv: str | Path = MIRROR_CSV,
    edits_path: str | None = None,
) -> BuildResult:
    app = app or load_app_config()
    taxonomy = load_taxonomy(taxonomy_path)
    rows, raws, counts = _enriched(app, taxonomy, taxonomy_path, accounts_path, mirror_csv, edits_path)
    overrides = budget_edits.overrides_for(raws, edits_path)
    df = annotate(rows, budget_model or load_budget_model(), overrides)
    qc = _qc(df, taxonomy, dict(counts))
    return BuildResult(cube=Cube(df), df=df, qc=qc)


_last_enriched: tuple | None = None


def _enriched(app, taxonomy, taxonomy_path, accounts_path, mirror_csv, edits_path) -> tuple[pd.DataFrame, list[dict], dict]:
    """Every row before the budget layer, its raw record, and the ingest counts. The last
    result is kept, because a budget edit or a sign-off leaves all of it as it was and
    reading the archive is most of the time a save takes. Callers must not write to it."""
    global _last_enriched
    key = (tuple(_stat(p) for p in [*app.resolved_archive_paths, taxonomy_path, accounts_path, mirror_csv]),
           manual_edits.status(), manual_edits.record_changes(edits_path))
    held = _last_enriched
    if held is not None and held[0] == key:
        return held[1]
    accounts = load_accounts(accounts_path)
    res = ingest(app.resolved_archive_paths,
                 overlay=lambda records: manual_edits.overlay(records, edits_path),
                 live_ids=load_live_ids(mirror_csv))
    raws = [t.raw for t in res.transactions if t.raw]
    if manual_edits.status() is None:
        manual = manual_edits.intent_module()
        aliases = merchant_merge.resolve(
            manual.load_intents(edits_path or manual_edits.edits_path()))
    else:
        aliases = {}
    made = enrich(res.transactions, taxonomy, accounts, aliases), raws, res.qc
    _last_enriched = key, made
    return made


def forget() -> None:
    """Make the next build read the archive again."""
    global _last_enriched
    _last_enriched = None


def _stat(path: str | Path) -> tuple:
    try:
        s = Path(path).stat()
        return str(path), s.st_mtime_ns, s.st_size
    except OSError:
        return str(path), 0, 0
