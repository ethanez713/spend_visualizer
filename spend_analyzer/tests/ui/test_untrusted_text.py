"""Bank text is data: a payee's name must never reach the browser as Markdown, where an image
would make it fetch a remote address, nor as HTML. The app's own components draw text nodes."""
import pytest
import streamlit as st

import budget_edits
import corrections as corr
import manual_edits

from tests.ui._harness import VIEWS, press, send, widget

HOSTILE = "![x](https://evil.example/p.png)<img src=x onerror=alert(1)>"


@pytest.fixture
def hostile_record(cube_df, monkeypatch):
    """The archive with its most frequent merchant renamed to an image link."""
    import ingest.pipeline
    spend = cube_df[(cube_df["flow"] == "spend") & cube_df["merchant_id"].str.startswith("ent_")]
    if spend.empty:
        pytest.skip("not the demo archive")
    entity = spend["merchant_id"].mode().iat[0]
    load = manual_edits.load_sources

    def renamed(*args, **kwargs):
        records = load(*args, **kwargs)
        for r in records:
            if r.get("merchant_entity_id") == entity:
                r.update(merchant_name=HOSTILE, name=HOSTILE)
        return records

    monkeypatch.setattr(manual_edits, "load_sources", renamed)
    monkeypatch.setattr(ingest.pipeline, "load_sources", renamed)
    st.cache_data.clear()
    yield next(r for r in renamed(_archives()) if r.get("merchant_entity_id") == entity)
    st.cache_data.clear()


def _archives():
    from config_io import load_app_config
    return load_app_config().resolved_archive_paths


def _markdown_surfaces(at) -> list[str]:
    texts = [str(el.value) for kind in ("markdown", "caption", "info", "warning", "error", "success", "subheader")
             for el in getattr(at, kind)]
    texts += [str(el.label) for kind in ("button", "checkbox", "toggle", "radio", "expander", "text_input", "number_input", "selectbox") for el in getattr(at, kind)]
    texts += [str(el.value) for el in at.toast]
    return texts + [str(o) for r in at.radio for o in r.options]


@pytest.mark.parametrize("view", VIEWS)
def test_given_a_payee_named_like_an_image_when_any_view_opens_then_it_is_escaped(
        view, hostile_record, boot_app):
    manual_edits.add_edit(hostile_record, scope="merchant", primary="TRAVEL",
                          detailed="TRAVEL_FLIGHTS", note=HOSTILE)
    budget_edits.append_edits([
        budget_edits.build_edit(hostile_record, scope="transaction", category=HOSTILE, note=HOSTILE),
        budget_edits.build_adjustment(day=hostile_record["date"], description=HOSTILE, category="Travel",
                                      amount=5.0, person=HOSTILE, note=HOSTILE)])
    corr.add_correction(scope="merchant", target={"label": HOSTILE, "merchant": HOSTILE},
                        original={"merchant_name": HOSTILE}, suggestion={"merchant_name": HOSTILE + "2"})

    at = boot_app(view)
    if view == "Spending":
        widget(at.text_input, key="txn_search").set_value(HOSTILE).run()
        _escaped(at)
        press(at, "txn_budget_open")
    if view == "Merchants":
        widget(at.text_input, key="merchant_search").set_value(HOSTILE).run()
        _escaped(at)
        press(at, "open_merge")
        _escaped(at)
        press(at, "fix_merchant")
    if view == "Review":
        widget(at.segmented_control, key="so_mode").set_value("Every charge").run()
        send(at, "so_group_pick", type="pick", id=HOSTILE)
    _escaped(at)


def _escaped(at) -> None:
    assert not at.exception, [str(e.value) for e in at.exception]
    assert not [t for t in _markdown_surfaces(at) if HOSTILE in t]
    assert not [el.proto.body for el in at.get("html") if "<img" in el.proto.body]
