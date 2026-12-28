"""Regression: the data cache must bust when the archive/config signature changes.

`app._load` is keyed on `_config_signature(app)` (archive + config mtime/size).
Streamlit's `st.cache_data` silently EXCLUDES parameters whose names start with an
underscore from the cache key — naming the parameter `_signature` pinned the cache to
the first load for the whole server session, so a pipeline run while the UI was open
never showed the new data. These tests call the real cached function with a stubbed
`build_cube` and assert on how often it actually executes.
"""
from types import SimpleNamespace

import pandas as pd

import app


def _stub_build_cube(calls):
    def _build():
        calls.append(1)
        return SimpleNamespace(df=pd.DataFrame({"x": [1]}), qc={})
    return _build


def test_same_signature_hits_cache(monkeypatch):
    calls: list = []
    monkeypatch.setattr(app, "build_cube", _stub_build_cube(calls))
    app._load.clear()
    app._load(("archive", 1.0, 10))
    app._load(("archive", 1.0, 10))
    assert len(calls) == 1, "identical signature must reuse the cached load"


def test_changed_signature_reloads(monkeypatch):
    calls: list = []
    monkeypatch.setattr(app, "build_cube", _stub_build_cube(calls))
    app._load.clear()
    app._load(("archive", 1.0, 10))
    app._load(("archive", 2.0, 11))  # archive mtime/size changed (new fetch)
    assert len(calls) == 2, "a changed signature must bust the cache and reload"


def _sig_names(sig) -> set:
    return {entry[0] for entry in sig if isinstance(entry, tuple)}


def test_personal_config_files_are_stat_in_the_data_root(monkeypatch, tmp_path):
    """accounts/budget.yaml live under the data root, not the project config dir.

    Statting them under CONFIG_DIR found nothing, so editing the real files never
    busted the cube cache. The two dirs collapse to one under
    SPEND_ANALYZER_CONFIG_DIR, so this test must point them somewhere different.
    """
    project, personal = tmp_path / "project", tmp_path / "personal"
    project.mkdir()
    personal.mkdir()
    (project / "app.yaml").write_text("archive_paths: []\n")
    (personal / "accounts.yaml").write_text("acc_1: {person: A}\n")
    (personal / "budget.yaml").write_text("goals: {}\n")
    mirror = tmp_path / "mirror.csv"
    monkeypatch.setattr(app, "CONFIG_DIR", project)
    monkeypatch.setattr(app, "PERSONAL_CONFIG_DIR", personal)
    monkeypatch.setattr(app, "MIRROR_CSV", mirror)
    cfg = SimpleNamespace(resolved_archive_paths=[])

    before = app._config_signature(cfg)
    assert _sig_names(before) == {"app.yaml", "accounts.yaml", "budget.yaml",
                                  "manual_edits.jsonl", str(mirror)}

    (personal / "accounts.yaml").write_text("acc_1: {person: A, include: false}\n")
    assert app._config_signature(cfg) != before, \
        "editing the personal accounts.yaml must bust the cube cache"


def test_given_the_collector_mirror_changes_when_signed_then_the_cube_cache_busts(
        monkeypatch, tmp_path):
    mirror = tmp_path / "mirror.csv"
    mirror.write_text("transaction_id\na\n")
    monkeypatch.setattr(app, "MIRROR_CSV", mirror)
    cfg = SimpleNamespace(resolved_archive_paths=[])

    before = app._config_signature(cfg)
    mirror.write_text("transaction_id\na\nb\n")

    assert app._config_signature(cfg) != before


def test_given_a_budget_edit_when_rebuilt_then_the_archive_is_not_read_again_but_a_category_edit_reads_it(
        monkeypatch, tmp_path):
    import json

    import data
    import manual_edits
    from config_io import AppConfig

    record = {"transaction_id": "t1", "account_id": "a", "amount": 12.0, "date": "2026-01-05", "name": "SHOP", "merchant_name": "Shop",
              "personal_finance_category": {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_GROCERIES", "confidence_level": "HIGH"}}
    archive, log = tmp_path / "archive.jsonl", tmp_path / "edits.jsonl"
    archive.write_text(json.dumps(record) + "\n")
    reads: list = []
    read = data.ingest
    monkeypatch.setattr(data, "ingest", lambda *a, **k: reads.append(1) or read(*a, **k))
    data.forget()

    def build():
        return data.build_cube(AppConfig(archive_paths=[str(archive)]), accounts_path=tmp_path / "none.yaml",
                               mirror_csv=tmp_path / "none.csv", edits_path=str(log)).df.iloc[0]

    def log_intent(**intent):
        with log.open("a") as f:
            f.write(json.dumps({"schema": 1, "scope": "transaction", "match": {"transaction_id": "t1"}, **intent}) + "\n")

    build()
    log_intent(id="b1", action="budget_edit", set={"budget_category": "Travel"})
    assert build()["budget_cat"] == "Travel" and len(reads) == 1
    log_intent(id="r1", action="revoke", revokes="b1")
    assert build()["budget_cat"] != "Travel" and len(reads) == 1
    if manual_edits.status() is None:
        log_intent(id="c1", action="edit", set={"primary": "TRAVEL", "detailed": "TRAVEL_LODGING"})
        assert build()["pfc_detailed"] == "TRAVEL_LODGING" and len(reads) == 2
    data.forget()
