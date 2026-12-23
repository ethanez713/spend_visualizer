"""Integration tests: build the real cube and assert the invariants."""
import pandas as pd
import pytest

from cube import CATEGORY_LEVELS, Cube, GroupingSpec
from data import build_cube
from enrich import enrich
from ingest.normalize import normalize_one
from taxonomy import load_taxonomy


@pytest.fixture(scope="module")
def built():
    try:
        return build_cube()
    except FileNotFoundError as e:
        # The real archive is produced by the upstream pipeline (finance_pipeline /
        # categorize.py). On a fresh checkout it doesn't exist yet — skip, don't fail.
        pytest.skip(f"real archive not available yet — run the pipeline first ({e})")


def test_pipeline_loads(built):
    assert not built.df.empty
    assert built.qc["n_transactions"] > 0


def test_no_double_count_along_any_grouping(built):
    cube = built.cube
    grand = cube.total(GroupingSpec(filters={"flow": "spend"}))["spend"]
    for col in CATEGORY_LEVELS + ["person", "channel"]:
        g = cube.rollup(GroupingSpec(group_by=[col], filters={"flow": "spend"},
                                     measures=["spend"], order_by=None))
        assert g["spend"].sum() == pytest.approx(grand, abs=0.01), col


def test_cc_payments_excluded_mortgage_kept():
    def flow(detailed):
        raw = {"transaction_id": "t", "amount": 100.0, "date": "2026-01-05", "name": "PAYMENT",
               "personal_finance_category": {"primary": "LOAN_PAYMENTS", "detailed": detailed}}
        return enrich([normalize_one(raw)], load_taxonomy())["flow"].iat[0]
    assert flow("LOAN_PAYMENTS_CREDIT_CARD_PAYMENT") == "excluded"
    assert flow("LOAN_PAYMENTS_MORTGAGE_PAYMENT") == "spend"


def test_spend_and_income_are_disjoint(built):
    df = built.df
    # a row contributes to exactly one of spend/income (excluded -> neither)
    both = df[(df["spend"] > 0) & (df["income"] > 0)]
    assert both.empty


def test_total_counts_hidden_rows_only_when_asked():
    rows = pd.DataFrame([{"spend": s, "income": 0.0, "count": 1, "flow": "spend", "hidden": h,
                          "date_resolved": "2026-01-01"} for s, h in ((10.0, False), (5.0, True))])
    cube = Cube(rows)
    assert cube.total(GroupingSpec())["spend"] == 10.0
    assert cube.total(GroupingSpec(include_hidden=True))["spend"] == 15.0
