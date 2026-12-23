from datetime import date

import pytest

from periods import add_months, covered_from, preset_range, previous_period

ANCHOR, EARLIEST = date(2026, 9, 29), date(2024, 10, 3)


@pytest.mark.parametrize("preset,expected", [
    ("This month", (date(2026, 9, 1), ANCHOR)),
    ("Last month", (date(2026, 8, 1), date(2026, 8, 31))),
    ("Last 3 months", (date(2026, 7, 1), ANCHOR)),
    ("Last 12 months", (date(2025, 10, 1), ANCHOR)),
    ("Year to date", (date(2026, 1, 1), ANCHOR)),
    ("Last year", (date(2025, 1, 1), date(2025, 12, 31))),
    ("All time", (EARLIEST, ANCHOR)),
])
def test_preset_ranges_are_anchored_on_the_latest_archive_date(preset, expected):
    assert preset_range(preset, ANCHOR, EARLIEST) == expected


def test_add_months_clamps_to_the_shorter_month_and_crosses_years():
    assert add_months(date(2026, 3, 31), -1) == date(2026, 2, 28)
    assert add_months(date(2026, 1, 15), -2) == date(2025, 11, 15)
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)


def test_whole_month_range_is_compared_with_the_whole_months_before_it():
    assert previous_period(date(2026, 2, 1), date(2026, 2, 28)) == (
        date(2026, 1, 1), date(2026, 1, 31))
    assert previous_period(date(2026, 1, 1), date(2026, 3, 31)) == (
        date(2025, 10, 1), date(2025, 12, 31))


def test_month_to_date_range_is_compared_with_the_same_days_a_period_earlier():
    assert previous_period(date(2026, 9, 1), date(2026, 9, 29)) == (
        date(2026, 8, 1), date(2026, 8, 29))
    # three months to date step back three months, not one
    assert previous_period(date(2026, 7, 1), date(2026, 9, 29)) == (
        date(2026, 4, 1), date(2026, 6, 29))


def test_arbitrary_range_is_compared_with_the_equal_span_immediately_before():
    assert previous_period(date(2026, 9, 10), date(2026, 9, 19)) == (
        date(2026, 8, 31), date(2026, 9, 9))


def test_complete_months_leave_out_a_clipped_first_month_but_keep_a_nearly_done_last_one():
    from periods import averaging_months, complete_months
    # starts on the 6th (clipped), ends two days short of month end (within tolerance)
    assert complete_months(date(2026, 3, 6), date(2026, 9, 28)) == [
        "2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09"]
    assert complete_months(date(2026, 9, 1), date(2026, 9, 12)) == []
    # no complete month in range: fall back to the months present
    assert averaging_months("2026-09-01", "2026-09-12", ["2026-09"]) == ["2026-09"]


def test_given_months_in_one_or_two_years_when_spanned_then_year_appears_only_when_they_differ():
    from periods import month_span
    assert month_span(["2026-04", "2026-09"]) == "Apr–Sep"
    assert month_span(["2025-11", "2026-03"]) == "Nov 2025–Mar 2026"


def test_a_period_is_covered_only_when_the_archive_starts_within_a_few_days_of_it():
    assert covered_from(date(2026, 1, 1), earliest=date(2025, 6, 9))
    assert covered_from(date(2026, 1, 1), earliest=date(2026, 1, 3))
    assert not covered_from(date(2026, 1, 1), earliest=date(2026, 1, 28))
