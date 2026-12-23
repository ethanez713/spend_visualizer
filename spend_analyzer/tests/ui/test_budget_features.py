"""The Budget tab with the optional settings configured: offsets, projects, indexed goals,
and the other averaging mode. The config is injected; the archive is the real one, read-only."""
from datetime import date

import config_io
from config_io import COMPLETE_MONTHS, MONTHS_WITH_DATA, Budget, Offset, Project

from periods import add_months
from tests.ui._harness import widget


def _no_history(monkeypatch, tmp_path):
    import legacy
    monkeypatch.setattr(legacy, "LEDGER", tmp_path / "absent_ledger.csv")
    monkeypatch.setattr(legacy, "GOALS", tmp_path / "absent_goals.json")


def _configured(monkeypatch, tmp_path):
    _no_history(monkeypatch, tmp_path)
    budget = Budget(goals={"Mortgage": 2000.0}, indexed_goals={"Dining Out": 400.0},
                    goal_base_year=2024, goal_inflation=0.03,
                    offsets=[Offset("Venmo - Income", {"Dining Out": 0.5, "Travel": 0.5}),
                             Offset("No Such Source", {"Travel": 1.0})],
                    projects=[Project("Remodel", 12000.0)], averaging=MONTHS_WITH_DATA)
    monkeypatch.setattr(config_io, "load_budget", lambda *a, **k: budget)


def test_given_offset_without_rows_when_budget_opens_then_a_note_names_it(
        monkeypatch, tmp_path, boot_app):
    _configured(monkeypatch, tmp_path)

    at = boot_app("Budget")

    assert any("No Such Source" in info.value for info in at.info)


def test_given_projects_configured_when_budget_opens_then_the_panel_and_grid_render(
        monkeypatch, tmp_path, boot_app):
    _configured(monkeypatch, tmp_path)

    at = boot_app("Budget")

    assert "Projects" in [h.value for h in at.subheader]
    assert "Monthly grid" in [e.label for e in at.expander]


def _with_converter_ledger(monkeypatch, tmp_path, **settings) -> None:
    ledger = tmp_path / "ledger.csv"
    ledger.write_text("Source,Date,Description,Category,Debit,Credit,Debit Less Credit,Account,Note\n"
                      "A,01/05/2026,Tacos,Dining Out,$10.00,,$10.00,,\n")
    budget = Budget(goals={"Dining Out": 1.0}, ledger_csv=str(ledger), **settings)
    monkeypatch.setattr(config_io, "load_budget", lambda *a, **k: budget)


def test_given_offset_toggle_off_when_budget_rerenders_in_either_source_then_source_row_is_gone(
        monkeypatch, tmp_path, boot_app):
    _no_history(monkeypatch, tmp_path)
    _with_converter_ledger(monkeypatch, tmp_path,
                           offsets=[Offset("Venmo - Income", {"Dining Out": 0.5, "Travel": 0.5})])

    at = boot_app("Budget")
    for source in ("Converter ledger", "Budget model"):
        widget(at.radio, key="budget_source").set_value(source).run()
        assert not at.exception
        widget(at.toggle, key="budget_offsets").set_value(False).run()
        assert not at.exception and not any("Venmo - Income" in repr(d.value) for d in at.dataframe)
        widget(at.toggle, key="budget_offsets").set_value(True).run()
        assert not at.exception


def test_given_months_with_data_configured_when_budget_opens_then_that_mode_is_selected(
        monkeypatch, tmp_path, boot_app):
    _configured(monkeypatch, tmp_path)

    at = boot_app("Budget")

    assert widget(at.radio, key="budget_averaging").value == MONTHS_WITH_DATA
    assert any("months that have spending" in c.value for c in at.caption)


def test_given_default_config_when_budget_opens_then_complete_months_is_selected(
        monkeypatch, tmp_path, boot_app):
    _no_history(monkeypatch, tmp_path)

    at = boot_app("Budget")

    assert widget(at.radio, key="budget_averaging").value == COMPLETE_MONTHS


def _imported_history(monkeypatch, tmp_path, cube_df):
    """Three sheet rows in the months just before the archive's first transaction."""
    import json

    import legacy
    first = date.fromisoformat(cube_df["date_resolved"].min()[:10])
    ledger, goals = tmp_path / "legacy_ledger.csv", tmp_path / "legacy_goals.json"
    ledger.write_text(
        "Source,Date,Description,Category,Debit,Credit,Debit Less Credit,Account,Note\n"
        + "".join(f"Bob,{add_months(first, -n):%m/%d/%Y},Venue,Wedding,$3000.00,,$3000.00,,\n"
                  for n in (1, 2, 14)), encoding="utf-8")
    goals.write_text(json.dumps({str(first.year - 1): {"Wedding": 2900}}))
    monkeypatch.setattr(legacy, "LEDGER", ledger)
    monkeypatch.setattr(legacy, "GOALS", goals)


def _budget_table(at):
    return next(df.value for df in at.dataframe if "% of Goal" in df.value.columns)


def _model_source(boot_app):
    """The Budget page on the budget model; the choice exists only beside a converter ledger."""
    at = boot_app("Budget")
    if any(r.key == "budget_source" for r in at.radio):
        widget(at.radio, key="budget_source").set_value("Budget model")
        at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def test_given_imported_history_when_budget_opens_then_the_note_and_history_panel_appear(
        monkeypatch, tmp_path, boot_app, cube_df):
    _imported_history(monkeypatch, tmp_path, cube_df)

    at = _model_source(boot_app)

    assert any("imported sheet history" in c.value for c in at.caption)
    assert "History by year" in [e.label for e in at.expander]


def test_given_imported_months_when_default_period_reaches_back_then_they_count_in_the_table(
        monkeypatch, tmp_path, boot_app, cube_df):
    _imported_history(monkeypatch, tmp_path, cube_df)

    at = _model_source(boot_app)

    grid = next(df.value for df in at.dataframe if "Annualized" in df.value.columns)
    assert "Wedding" in grid.index


def test_given_the_converter_ledger_selected_when_history_is_imported_then_it_is_not_mixed_in(
        monkeypatch, tmp_path, boot_app, cube_df):
    _imported_history(monkeypatch, tmp_path, cube_df)
    _with_converter_ledger(monkeypatch, tmp_path)

    at = boot_app("Budget")
    assert widget(at.radio, key="budget_source").value == "Converter ledger"

    assert "Wedding" not in _budget_table(at).index
