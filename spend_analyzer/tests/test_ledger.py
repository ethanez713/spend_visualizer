"""Tests for the external budget-ledger source (opt-in Budget-tab path).

Covers the CSV loader's parsing/fail-soft behavior, the category × month pivot
with its supported filters, and the budget.yaml `ledger.csv` switch + resolution.
"""
import csv
from pathlib import Path

from config_io import DATA_ROOT, Budget, load_budget
from ledger import load_ledger, monthly_pivot

_HEADER = ["Source", "Date", "Description", "Category",
           "Debit", "Credit", "Debit Less Credit"]

# One row per case: mixed date formats, a comma'd amount, a refund (negative net),
# a zero amount, a missing date, and an unparseable date.
_ROWS = [
    ["Alice", "06/10/2026", "Cafe", "Dining Out", "$45.25", "", "$45.25"],
    ["Bob", "04-15-2026", "Airline", "Travel", "", "$210.50", "-$210.50"],
    ["Alice", "06/02/2026", "Grocer", "Groceries", "$1,234.56", "", "$1,234.56"],
    ["Alice", "06/01/2026", "Refund", "House", "", "$25.75", "-$25.75"],
    ["Alice", "06/03/2026", "ZeroRow", "Other", "$0.00", "", "$0.00"],
    ["Alice", "", "NoDate", "Other", "$5.00", "", "$5.00"],
    ["Alice", "not-a-date", "BadDate", "Other", "$7.00", "", "$7.00"],
]


def _write_ledger(path: Path, rows=_ROWS) -> Path:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(_HEADER)
        w.writerows(rows)
    return path


def test_load_ledger_parses_money_dates_and_drops_non_transactions(tmp_path):
    df = load_ledger(_write_ledger(tmp_path / "ledger.csv"))

    # zero amount, blank date, and unparseable date are all dropped (fail-soft).
    assert set(df["category"]) == {"Dining Out", "Travel", "Groceries", "House"}
    assert len(df) == 4

    by_cat = df.set_index("category")
    assert by_cat.loc["Dining Out", "month"] == "2026-06"
    assert by_cat.loc["Travel", "month"] == "2026-04"     # M-D-Y format also parses
    assert by_cat.loc["Travel", "person"] == "Bob"
    assert by_cat.loc["Groceries", "spend"] == 1234.56    # comma'd amount
    assert by_cat.loc["House", "spend"] == -25.75         # refund stays negative


def test_load_ledger_missing_file_returns_empty():
    df = load_ledger("/no/such/ledger.csv")
    assert df.empty
    assert list(df.columns) == ["person", "date", "month", "category", "spend"]


def test_load_ledger_wrong_schema_returns_empty(tmp_path):
    p = tmp_path / "notledger.csv"
    p.write_text("a,b,c\n1,2,3\n", encoding="utf-8")
    assert load_ledger(p).empty


def test_monthly_pivot_groups_category_by_month(tmp_path):
    df = load_ledger(_write_ledger(tmp_path / "ledger.csv"))
    piv = monthly_pivot(df)

    assert sorted(piv.index) == ["Dining Out", "Groceries", "House", "Travel"]
    assert sorted(piv.columns) == ["2026-04", "2026-06"]
    assert piv.loc["Dining Out", "2026-06"] == 45.25
    assert piv.loc["Travel", "2026-04"] == -210.50
    assert piv.loc["Dining Out", "2026-04"] == 0.0        # filled, not NaN


def test_monthly_pivot_person_filter(tmp_path):
    df = load_ledger(_write_ledger(tmp_path / "ledger.csv"))
    piv = monthly_pivot(df, persons=["Bob"])
    assert list(piv.index) == ["Travel"]


def test_monthly_pivot_date_window_excludes_earlier_months(tmp_path):
    df = load_ledger(_write_ledger(tmp_path / "ledger.csv"))
    piv = monthly_pivot(df, date_from="2026-05-01")
    assert list(piv.columns) == ["2026-06"]               # April (Travel) dropped
    assert "Travel" not in piv.index


def test_budget_without_ledger_key_is_none(tmp_path):
    p = tmp_path / "budget.yaml"
    p.write_text("period: monthly\ngoals:\n  Mortgage: 2000\n", encoding="utf-8")
    assert load_budget(p).resolved_ledger_csv is None


def test_budget_ledger_key_absolute_path_passes_through(tmp_path):
    p = tmp_path / "budget.yaml"
    p.write_text(f"goals: {{}}\nledger:\n  csv: {tmp_path / 'x.csv'}\n", encoding="utf-8")
    assert load_budget(p).resolved_ledger_csv == str(tmp_path / "x.csv")


def test_budget_ledger_relative_path_resolves_from_data_root():
    b = Budget(ledger_csv="spend_analyzer/data/budget_ledger.csv")
    resolved = Path(b.resolved_ledger_csv)
    assert resolved.is_absolute()
    assert resolved == (DATA_ROOT / "spend_analyzer/data/budget_ledger.csv").resolve()


def test_pivot_date_filter_matches_the_cube_day_precision(tmp_path):
    """A partial boundary month must not pull in the whole month.

    The filter compared YYYY-MM-DD bounds against the row's MONTH, so any range
    not landing on month boundaries made the Budget tab's ledger source disagree
    with its cube source.
    """
    led = load_ledger(_write_ledger(tmp_path / "ledger.csv"))

    # June rows: 06/01 House -25.75, 06/02 Groceries 1234.56, 06/10 Dining Out 45.25.
    mid_june = monthly_pivot(led, date_from="2026-06-02", date_to="2026-06-09")
    assert set(mid_june.index) == {"Groceries"}
    assert mid_june.loc["Groceries", "2026-06"] == 1234.56

    whole_june = monthly_pivot(led, date_from="2026-06-01", date_to="2026-06-30")
    assert set(whole_june.index) == {"House", "Groceries", "Dining Out"}


def test_given_a_file_that_is_not_a_table_when_loaded_then_empty_not_fatal(tmp_path):
    empty, binary = tmp_path / "empty.csv", tmp_path / "binary.csv"
    empty.write_bytes(b"")
    binary.write_bytes(b"\xff\xfe\x00\x81")
    assert load_ledger(empty).empty and load_ledger(binary).empty


def test_given_settings_of_the_wrong_type_when_the_budget_loads_then_they_are_skipped(tmp_path):
    path = tmp_path / "budget.yaml"
    path.write_text("goals: {Groceries: 100}\ngoal_index: 3\nledger: out.csv\n"
                    "offsets: {source: X}\nprojects: Kitchen\n", encoding="utf-8")

    budget = load_budget(path)

    assert budget.goals == {"Groceries": 100.0} and budget.ledger_csv is None
    assert budget.offsets == [] and budget.projects == []
