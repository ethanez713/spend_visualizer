"""Boot + cross-view consistency: every view renders, and the views agree.

Only the active view runs, so each one is opened in turn over the real archive —
the class of bug previously only caught by opening the app by hand.
"""
import pytest
from streamlit.testing.v1 import AppTest

from tests.ui._harness import APP, VIEWS, data, figure, go, money_to_f, press, require_archive, rows, says, send, shown, value, widget


@pytest.mark.parametrize("view", VIEWS)
def test_given_real_archive_when_view_opened_then_it_renders_without_exception(at, view):
    go(at, view)


def test_given_default_filters_when_booted_then_totals_tie_out_across_views(at):
    # The UI-level face of the no-double-count invariant.
    total = money_to_f(figure(at, "spend_figures", "Total"))
    go(at, "Cash flow")
    spend, income, net = (money_to_f(figure(at, "cash_figures", name)) for name in ("Spending", "Income", "Net"))
    assert abs(spend - total) <= 1, (total, spend)
    assert abs((income - total) - net) <= 1, (income, total, net)


def test_given_missing_archive_when_app_boots_then_friendly_error_not_crash(monkeypatch, tmp_path):
    import config_io
    cfg = config_io.AppConfig(archive_paths=[str(tmp_path / "missing.jsonl")])
    monkeypatch.setattr(config_io, "load_app_config", lambda *a, **k: cfg)
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert says(at, "Archive not found") and says(at, "missing.jsonl")


def test_given_a_damaged_config_file_when_app_boots_then_it_names_the_file_and_line(monkeypatch, tmp_path):
    import config_io
    require_archive()
    damaged = tmp_path / "budget.yaml"
    damaged.write_text("categories:\n  Rent: [unclosed\n", encoding="utf-8")
    load = config_io.load_budget
    monkeypatch.setattr(config_io, "PERSONAL_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_io, "load_budget", lambda: load(damaged))
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert says(at, "budget.yaml cannot be read") and says(at, "Line 3")


def test_given_spending_and_budget_when_opened_then_averages_name_their_period(boot_app):
    columns = {c["t"]: c for c in data(boot_app("Spending"), "spend_grid_tier1")["columns"]}
    assert "Whole months only" in columns["Avg / mo"]["tip"]
    heads = [c["t"] for c in data(boot_app("Budget"), "budget_pick")["columns"]]
    assert any(h[:4].isdigit() and h.endswith(" avg") for h in heads) and any(h.endswith("-mo avg") for h in heads)


def test_given_a_yearly_figure_when_spending_opens_then_it_says_what_it_measures(boot_app):
    items = {f["label"]: f for f in data(boot_app("Spending"), "spend_figures")["figures"]}
    assert "times 12" in items["A year at this rate"]["tip"]


def test_given_a_month_in_progress_when_cash_flow_opens_then_it_is_labelled_partial(boot_app, cube_df):
    from periods import month_end
    from datetime import date
    last = date.fromisoformat(cube_df["date_resolved"].max()[:10])
    if last == month_end(last):
        pytest.skip("the archive ends with a whole month")
    at = boot_app("Cash flow")
    assert says(at, "Lighter bars are only partly inside")
    assert any(data(at, "cash_chart")["partial"])
    for timeframe in ("Quarter", "Year"):
        widget(at.segmented_control, key="cash_timeframe").set_value(timeframe).run()
        assert not at.exception and rows(at, "cash_pick")


@pytest.mark.parametrize("old, title", [("Drilldown", "Transactions"), ("Transactions", "Transactions"), ("Overview", "Categories")])
def test_given_an_old_view_link_when_opened_then_it_lands_on_the_page_that_replaced_it(old, title):
    require_archive()
    at = AppTest.from_file(APP, default_timeout=60)
    at.query_params["view"] = old
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert says(at, title)


def test_given_work_waiting_when_any_page_opens_then_the_sidebar_counts_it(boot_app):
    at = boot_app("Month")
    labels = [link.proto.label for link in at.get("page_link")]
    assert any(label.startswith("Review **") for label in labels)


def test_given_a_category_on_month_when_pressed_then_spending_opens_on_it_for_that_month(boot_app):
    at = boot_app("Month")
    category = next(iter(rows(at, "month_categories")))

    send(at, "month_categories", type="pick", id=category)

    assert any((b.key or "").startswith("chip_") for b in at.button)
    assert shown(at, "spend_list") is not None


def test_given_an_earlier_month_when_stepped_to_then_the_page_is_about_it(boot_app, cube_df):
    if cube_df["month"].nunique() < 2:
        pytest.skip("one month in the archive")
    at = boot_app("Month")
    now = data(at, "month_figures")

    press(at, "month_back")

    assert data(at, "month_figures") != now
    press(at, "month_on")
    assert data(at, "month_figures") == now


@pytest.mark.parametrize("chosen", [None, "last_month"])
def test_given_the_archives_first_month_when_opened_then_it_shows_without_a_comparison(boot_app, cube_df, chosen):
    if cube_df["month"].nunique() < 2:
        pytest.skip("one month in the archive")
    at = boot_app("Month")
    if chosen:
        at.session_state["month_compare"] = chosen
    for _ in range(cube_df["month"].nunique() - 1):
        press(at, "month_back")

    assert not at.exception, [str(e.value) for e in at.exception]
    assert widget(at.radio, key="month_compare").options == ["Nothing earlier"]


def test_given_every_line_of_the_checks_when_opened_then_the_sums_pass(boot_app):
    checks = rows(boot_app("Checks"), "qc_sum_rows")
    assert checks and all(c["ok"]["ok"] for c in checks.values())
    assert len({value(c["value"]) for c in checks.values()}) == 1
