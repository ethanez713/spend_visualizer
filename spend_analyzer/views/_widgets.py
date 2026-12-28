"""The Fix dialog: why a charge has its category, and the ways to change it."""
from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pandas as pd
import streamlit as st

import corrections as corr
import manual_edits
import merchant_merge
import page_nav
import rules_bridge
import ui
from ui.bar import day
from ui.dialogs import close, dialog
from viz import PROVENANCE_BADGES, blank_if_missing, category_pair, humanize_atom, md_text, money_cents, plural, rule_reason

PREVIEW_ROWS = 200


# Read only by everyone: cache_data would copy the whole index on every lookup.
@st.cache_resource(show_spinner=False)
def _raw_index(sig: tuple) -> dict[str, dict]:
    """Raw archive records by transaction_id (sig = manual_edits.records_sig)."""
    return manual_edits.raw_index()


@st.cache_data(show_spinner=False)
def _rule_details(sig: tuple) -> dict[str, dict]:
    """Rule tables keyed by rule_id (sig = config/memory/archive stats)."""
    try:
        return rules_bridge.rule_details()
    except Exception:  # noqa: BLE001 — no transformer repo ⇒ no rule lookups
        return {}


def all_raw_records() -> list[dict]:
    return list(_raw_index(manual_edits.records_sig()).values())


def raw_record(transaction_id: str) -> dict | None:
    """The full archive record behind a cube row (what an intent is built from)."""
    return _raw_index(manual_edits.records_sig()).get(str(transaction_id))


def _txt(v) -> str:
    """A row field as display text ('' for None/NaN)."""
    v = blank_if_missing(v)
    return "" if v is None else str(v)


def provenance_steps(row) -> list[tuple[str, str]]:
    """The decision chain for one row, as label and value: what the bank said, who changed
    it, the rule that matched, and any suggestion still waiting."""
    step, reason = _txt(row.get("category_update_step")), _txt(row.get("category_update_reason"))
    current = category_pair(_txt(row.get("pfc_primary")), _txt(row.get("pfc_detailed")))
    details = _rule_details(rules_bridge.tables_sig())
    steps = [("Category", current)]
    if step:
        steps.append(("Bank said", category_pair(_txt(row.get("original_pf_primary")), _txt(row.get("original_pf_detailed")))))
        sure = _txt(row.get("category_update_confidence"))
        steps.append(("Changed by", f"{PROVENANCE_BADGES.get(step, step)}, {rule_reason(reason)}" + (f", confidence {sure}" if sure else "")
                      + (". Revoke it on Overrides" if step == "manual" else "")))
        steps += _rule_steps(details.get(reason))
    else:
        steps.append(("Set by", "the bank; no rule changed it"))
    if _txt(row.get("review_pending")) == "True":
        why = _txt(row.get("review_reason"))
        steps.append(("Suggested", category_pair(_txt(row.get("review_primary")), _txt(row.get("review_detailed")))
                      + f", by {_txt(row.get('review_source'))}: {rule_reason(why)}"))
        steps += _rule_steps(details.get(why))
    return steps


def _rule_steps(rule: dict | None) -> list[tuple[str, str]]:
    if not rule:
        return []
    return [("Rule", f"{rule['rule_id']} ({rule['kind']}, {rule['origin']}, trust {rule['trust']}): "
                     f"{rule['pattern']} is {category_pair(rule['primary'], rule['detailed'])}")]


def shown_row(transaction_id: str) -> pd.Series | None:
    """The enriched row behind a transaction id on the page."""
    df = st.session_state[page_nav.CUBE_KEY].df
    hit = df[df["transaction_id"].astype(str) == str(transaction_id)]
    return hit.iloc[0] if len(hit) else None


_FIXES = {"category": "Category", "budget": "Budget line", "triage": "Note for triage"}


@dialog("Fix")
def open_fix(transaction_id: str, scope: str = "transaction") -> None:
    row = shown_row(transaction_id)
    if row is None:
        ui.attention("Charge not found", "It is not in the archive any more.")
        return
    label = f"{row['merchant']}, {money_cents(row['display_amount'])}, {day(date.fromisoformat(row['date_resolved'][:10]), year=True)}"
    ui.lines([("Charge", label), ("Description", _txt(row.get("name"))),
              ("Account", ", ".join(filter(None, [_txt(row.get("account_name")), _txt(row.get("person"))]))),
              *provenance_steps(row)])
    what = st.segmented_control("Fix", list(_FIXES), format_func=_FIXES.get, default="category", required=True,
                                key="fix_what", label_visibility="collapsed")
    key = f"txn_{transaction_id}"
    if what == "category":
        recategorize_form(row=row, key=key, default_scope=scope)
    elif what == "budget":
        from views._budget_edit import budget_form
        budget_form(pd.DataFrame([row]), search="", key="fix_budget")
    else:
        correction_form(scope=scope, key=key,
                        original={"tier1": row.get("tier1"), "tier2": row.get("tier2"),
                                  "pfc_detailed": row.get("pfc_detailed"), "merchant_name": row.get("merchant")},
                        target={"label": label, "transaction_id": str(transaction_id), "merchant": str(row.get("merchant"))})


@dialog("Note for triage")
def open_triage(column: str, values: list, names: list[str], originals: list[dict]) -> None:
    """A note about whole categories or merchants, one at a time."""
    at = names.index(st.selectbox("About", names, key="triage_about")) if len(names) > 1 else 0
    correction_form(scope=column, original=originals[at], target={"label": names[at], column: str(values[at])},
                    key=f"flagcat_{column}_{values[at]}")


def recategorize_form(*, row, key: str, default_scope: str = "transaction") -> None:
    """Pick a correct PFC category → append a manual-edit INTENT to the transformer.

    Nothing is edited here (the archive stays read-only): the transformer's manual
    stage replays the intent on the next categorize run — and every run after, so the
    edit survives ``--full`` re-audits. Merchant scope covers ALL of the merchant's
    transactions, current and future. Not inside ``st.form``: the detailed dropdown
    must re-populate when the primary changes, and forms batch widget updates.
    """
    err = manual_edits.status()
    if err:
        ui.note(f"Categories cannot be changed: {err}", "bad")
        return
    raw = raw_record(row.get("transaction_id"))
    if raw is None:
        ui.note("This charge is not in the archive file. Reload and try again.", "bad")
        return
    pfc = raw.get("personal_finance_category") or {}
    cur_p, cur_d = pfc.get("primary"), pfc.get("detailed")
    primaries, detailed_map = manual_edits.taxonomy()
    c1, c2 = st.columns(2)
    p = c1.selectbox("Category", primaries,
                     index=primaries.index(cur_p) if cur_p in primaries else 0,
                     format_func=lambda p: humanize_atom(p).capitalize(), key=f"rc_p_{key}")
    details = detailed_map[p]
    d = c2.selectbox("Subcategory", details,
                     index=details.index(cur_d) if cur_d in details else 0,
                     format_func=lambda d: humanize_atom(d.removeprefix(p + "_") or d).capitalize(),
                     key=f"rc_d_{key}")
    merchant = raw.get("merchant_name") or row.get("merchant") or "this merchant"
    has_merchant = bool(raw.get("merchant_entity_id") or raw.get("merchant_name"))
    # Plaid names no merchant on these rows, so only the description can generalize.
    scopes = ["transaction", "merchant", "description"] if has_merchant \
        else ["transaction", "description"]
    amount = money_cents(float(raw.get("amount") or 0)).replace("$", "\\$")
    labels = {"transaction": f"This charge ({row.get('date_resolved')}, {amount})",
              "merchant": f"Every charge from {md_text(merchant)}, past and future",
              "description": "Every charge whose description contains a phrase"}
    scope = st.radio(
        "Apply to", scopes, format_func=labels.get, key=f"rc_s_{key}",
        index=scopes.index(default_scope) if default_scope in scopes else 0)
    phrase = _description_rule(raw, d, key) if scope == "description" else None
    note = st.text_input("Note", key=f"rc_n_{key}", placeholder="Why, for later")
    if st.button("Save", key=f"rc_b_{key}", type="primary"):
        records = all_raw_records()
        sources = merchant_merge.representatives(raw, records) if scope == "merchant" else [raw]
        try:
            edits = [manual_edits.build_edit(r, scope=scope, primary=p, detailed=d, note=note,
                                             phrase=phrase) for r in sources]
            if all(_detailed(r) == d for r in manual_edits.covered_records(edits, records)):
                st.warning("Everything this covers already has that category.")
                return
        except (ValueError, OSError) as e:
            st.error(md_text(f"Could not save: {e}"))
            return
        save_and_rerun(lambda: manual_edits.append(edits),
                       f"Saved: {humanize_atom(d).capitalize()}. Revoke it on Overrides.")


def save_and_rerun(write: Callable[[], object], done: str, *, after: Callable[[], object] | None = None) -> None:
    """Run a write to the edit log. On success confirm it and rerun, so every figure on the
    page includes it and any dialog closes; on failure say why and leave the form as it was."""
    try:
        write()
    except (ValueError, OSError) as e:
        st.error(md_text(f"Could not save: {e}"))
        return
    if after:
        after()
    close()
    st.toast(md_text(done))
    st.rerun()


def _detailed(raw: dict) -> str | None:
    return (raw.get("personal_finance_category") or {}).get("detailed")


def _description_rule(raw: dict, detailed: str, key: str) -> str:
    """The phrase input, with a live preview of what a rule on it would cover: a phrase one
    token too short sweeps in other payees, and that shows here before anything is saved.
    """
    default = manual_edits.normalize_phrase(raw.get("name") or raw.get("merchant_name") or "")
    phrase = st.text_input(
        "Description contains", value=default, key=f"rc_ph_{key}",
        help="Matched as whole words, ignoring case, digits and punctuation. "
             "Applies to past and future transactions.")
    hits = manual_edits.description_matches(all_raw_records(), phrase)
    if not hits:
        ui.note("No charge matches. Use at least four letters from the description.")
        return phrase
    changing = {id(r) for r in hits if _detailed(r) != detailed}
    payees = {manual_edits.normalize_phrase(r.get("merchant_name") or r.get("name") or "")
              for r in hits}
    ui.note(f"{plural(len(hits), 'charge')}, {plural(len(payees), 'payee')}, {len(changing):,} would change category")
    hits = sorted(hits, key=lambda r: r.get("authorized_date") or r.get("date") or "", reverse=True)
    ui.table(f"preview_{key}", [ui.col("date", "Date", 92), ui.col("amount", "Amount", 86, "r"), ui.col("text", "Description", None, min=150),
                                ui.col("merchant", "Merchant", 140), ui.col("now", "Category", 150), ui.col("changes", "Changes", 74)],
             [{"id": str(i), "c": {
                 "date": r.get("authorized_date") or r.get("date"), "amount": ui.cell(money_cents(float(r.get("amount") or 0)), s=float(r.get("amount") or 0)),
                 "text": r.get("name"), "merchant": r.get("merchant_name") or "", "now": humanize_atom(_detailed(r)).capitalize(),
                 "changes": ui.cell("yes", tone="accent") if id(r) in changing else ui.cell("no", tone="muted")}}
              for i, r in enumerate(hits[:PREVIEW_ROWS])], label="Charges this covers", rh=26, maxh=220)
    if len(hits) > PREVIEW_ROWS:
        ui.note(f"Newest {PREVIEW_ROWS} of {len(hits):,}")
    return phrase


def correction_form(*, scope: str, original: dict, target: dict, key: str) -> None:
    """Note a miscategorization for triage. It changes no record: it queues the original and
    a suggested diff. A category fix is better made with ``recategorize_form``; this is for
    merchant names and taxonomy fixes."""
    ui.note("Changes nothing by itself. It is listed under Overrides, Triage notes.")
    with st.form(f"corr_{key}", clear_on_submit=True, border=False):
        c1, c2 = st.columns(2)
        fields = {"tier1": c1.text_input("Category", value=original.get("tier1") or ""),
                  "tier2": c2.text_input("Subcategory", value=original.get("tier2") or ""),
                  "pfc_detailed": c1.text_input("Bank code", value=original.get("pfc_detailed") or ""),
                  "merchant_name": c2.text_input("Merchant", value=original.get("merchant_name") or "")}
        note = st.text_input("Note", placeholder="Why it is wrong")
        layer = st.radio("Fix belongs to", [None, *corr.LAYERS], key=f"corr_layer_{key}",
                         format_func=lambda layer: corr.LAYERS[layer] if layer else "Decide from the fields changed")
        if st.form_submit_button("Add note", type="primary"):
            suggestion = {k: v for k, v in fields.items() if v and v != str(original.get(k) or "")}
            if not suggestion:
                st.warning("Change at least one field first.")
                return
            corr.add_correction(scope=scope, target=target, original=original,
                                suggestion=suggestion, layer=layer, note=note)
            close()
            st.toast("Noted. It is listed under Overrides, Triage notes.")
            st.rerun()
