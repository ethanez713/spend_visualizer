"""The report-only correction queue: add via the form, list, delete.

conftest redirects corrections.STORE to tmp_path, so every append/delete here
hits a throwaway file. The form under test is the Fix dialog's 'Note for triage'.
"""
import corrections as corr

from tests.ui._harness import go, open_first_merchant, rows, says, send, widget


def _open_note_form(at) -> None:
    open_first_merchant(at)
    widget(at.segmented_control, key="fix_what").set_value("triage").run()
    assert not at.exception, [str(e.value) for e in at.exception]


def test_given_merchant_name_fix_when_submitted_then_correction_recorded_upstream(at):
    _open_note_form(at)
    box = widget(at.text_input, label="Merchant")
    box.set_value((box.value or "Unknown") + " (fixed)")
    widget(at.radio, label="Fix belongs to").set_value("upstream")
    widget(at.button, label="Add note").click()
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]

    recs = corr.load_corrections()
    assert len(recs) == 1, recs
    assert recs[0]["layer"] == "upstream" and recs[0]["scope"] == "merchant"
    assert recs[0]["suggestion"]["merchant_name"].endswith("(fixed)")
    # the post-submit rerun lists it on the Overrides page
    go(at, "Overrides")
    assert says(at, "1 for the collector") and recs[0]["id"] in rows(at, "ov_note_rows")


def test_given_no_field_changed_when_submitted_then_warning_and_nothing_stored(at):
    _open_note_form(at)
    widget(at.button, label="Add note").click()
    at.run()
    assert any("Change at least one field" in str(w.value) for w in at.warning)
    assert corr.load_corrections() == []


def test_given_recorded_correction_when_deleted_then_queue_empty(boot_app):
    seeded = corr.add_correction(scope="merchant", target={"label": "T", "merchant": "T"},
                                 original={"merchant_name": "T"},
                                 suggestion={"merchant_name": "U"}, note="seed")
    at = boot_app("Overrides")
    send(at, "ov_note_rows", type="act", id=seeded["id"], act="delete")
    assert corr.load_corrections() == []


def test_given_a_chosen_layer_when_the_changed_field_suggests_another_then_the_choice_holds(at):
    _open_note_form(at)
    widget(at.text_input, label="Merchant").set_value("Renamed")
    widget(at.radio, label="Fix belongs to").set_value("local")
    widget(at.button, label="Add note").click()
    at.run()
    assert [r["layer"] for r in corr.load_corrections()] == ["local"]


def test_given_notes_when_clear_all_is_pressed_then_they_go_only_once_confirmed(boot_app):
    corr.add_correction(scope="merchant", target={"label": "T"}, original={"merchant_name": "T"}, suggestion={"merchant_name": "U"})
    at = boot_app("Overrides")
    widget(at.button, key="notes_clear").click().run()
    assert len(corr.load_corrections()) == 1
    widget(at.button, key="clear_notes_confirm").click().run()
    assert not at.exception and corr.load_corrections() == []
