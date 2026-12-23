"""Reusable UI fragments: recategorize/correction forms, transaction table, hide button."""
from __future__ import annotations

from collections.abc import Callable

import pandas as pd
import streamlit as st

from budget_model import explain as explain_budget_model
import corrections as corr
import manual_edits
import merchant_merge
import rules_bridge
import state
from viz import (PROVENANCE_BADGES, blank_if_missing, category_pair, humanize_atom, md_code, md_text, money_cents, money_md, net_amount, plural,
                 provenance_why, rows_key, table_height)

# Columns shown in a raw transaction-detail table.
# What a person scans for comes first; the raw description and the provenance codes
# sit at the right, past the fold on a laptop screen.
_TXN_COLS = ["date_resolved", "display_amount", "merchant", "budget_cat", "tier1", "tier2",
             "person", "account_name", "budget_note", "name", "why", "atom_display",
             "confidence"]


MAX_OPEN_FORMS = 6


def transaction_detail(rows: pd.DataFrame, title: str = "Transactions",
                       key: str = "txn", *, sort: str = "abs_amount",
                       ascending: bool = False, max_rows: int = 15, open_row=None) -> None:
    """Render the transactions behind a slice/merchant with a flag column.

    Checking on a row opens a transaction-scoped correction form (prefilled
    from that row). Flagging never edits records — it feeds the report. ``open_row`` adds an
    Open tick that calls it with the row: st.data_editor has no row selection.
    """
    if rows.empty:
        st.caption("No transactions.")
        return
    ordered = rows.sort_values(sort, ascending=ascending, kind="stable").reset_index(drop=True)
    view = ordered.copy()
    view["atom_display"] = view["atom"].map(humanize_atom)
    if "category_update_step" in view.columns:
        pend = (view["review_pending"] if "review_pending" in view.columns
                else [False] * len(view))
        view["why"] = [
            provenance_why(s, r, bool(p)) for s, r, p in zip(
                view["category_update_step"], view["category_update_reason"], pend)]
    cols = [c for c in _TXN_COLS if c in view.columns]
    disp = view[cols].copy()
    disp.insert(0, "Flag", False)
    if open_row:
        disp.insert(1, "Open", False)

    st.caption(f"{md_text(title)} — {plural(len(disp), 'transaction')} · {"net " if rows["flow"].nunique() > 1 else ""}{money_md(net_amount(rows))}  "
               "·  tick Flag on a row to fix its category")
    edited = st.data_editor(
        disp.style.format({"display_amount": money_cents}), width="stretch", hide_index=True,
        key=rows_key(f"txned_{key}", ordered["transaction_id"]),
        height=table_height(len(disp), max_rows),
        disabled=[c for c in disp.columns if c not in ("Flag", "Open")],
        column_config={
            "Flag": st.column_config.CheckboxColumn("Flag", width="small",
                                                  help="Flag this transaction for correction"),
            "Open": st.column_config.CheckboxColumn("Open", width="small",
                                                    help="See every transaction from this merchant"),
            "date_resolved": st.column_config.TextColumn("Date"),
            "name": st.column_config.TextColumn("Description", width="medium"),
            "merchant": st.column_config.TextColumn("Merchant", width="medium"),
            "tier1": "Category",
            "tier2": "Subcategory",
            "atom_display": "Atom",
            "budget_cat": st.column_config.TextColumn(
                "Budget", help="The category the Budget tab counts this under; blank means "
                               f"it is not budget spending.\n\n{explain_budget_model()}"),
            "budget_note": st.column_config.TextColumn("Note"),
            "display_amount": st.column_config.NumberColumn(
                "Amount", help="A negative amount is a refund."),
            "person": "Person",
            "account_name": "Account",
            "why": st.column_config.TextColumn(
                "Why", help="Who set this category: rule · LLM · "
                            "review · manual override · blank = Plaid default. "
                            "A pending suggestion awaits review."),
        },
    )
    if open_row and edited["Open"].any():
        open_row(ordered.iloc[edited["Open"].tolist().index(True)])
    flagged = [i for i, f in enumerate(edited["Flag"].tolist()) if f]
    if len(flagged) > MAX_OPEN_FORMS:
        st.caption(f"Showing the first {MAX_OPEN_FORMS} of {len(flagged)} flagged transactions.")
    for i in flagged[:MAX_OPEN_FORMS]:
        r = ordered.iloc[i]
        label = f"{r.get('merchant')} · {money_cents(r.get('display_amount', 0))} · {r.get('date_resolved')}"
        fix_categorization(row=r, label=label, key=f"txn_{key}_{r['transaction_id']}", expanded=True)


def hide_button(dim: str, value, label: str, *, key: str) -> None:
    """An 'eye' toggle that hides/shows a category across all views."""
    hidden = state.is_hidden(dim, value)
    icon = "Show" if hidden else "Hide"
    if st.button(f"{icon} {md_text(label)}", key=key):
        state.toggle_hidden(dim, value, label)
        st.rerun()


# ── Recategorize (PFC) → the transformer's manual-edit intent log ─────────────

@st.cache_data(show_spinner=False)
def _raw_index(sig: tuple) -> dict[str, dict]:
    """Raw archive records by transaction_id (sig = archive mtimes, busts the cache)."""
    return manual_edits.raw_index()


@st.cache_data(show_spinner=False)
def _rule_details(sig: tuple) -> dict[str, dict]:
    """Rule tables keyed by rule_id (sig = config/memory/archive stats)."""
    try:
        return rules_bridge.rule_details()
    except Exception:  # noqa: BLE001 — no transformer repo ⇒ no rule lookups
        return {}


def all_raw_records() -> list[dict]:
    return list(_raw_index(manual_edits.archive_sig()).values())


def raw_record(transaction_id: str) -> dict | None:
    """The full archive record behind a cube row (what an intent is built from)."""
    return _raw_index(manual_edits.archive_sig()).get(str(transaction_id))


def _txt(v) -> str:
    """A row field as display text ('' for None/NaN)."""
    v = blank_if_missing(v)
    return "" if v is None else str(v)


def provenance_explain(row) -> None:
    """The decision chain for one row: Plaid original → who changed it → final.

    Includes the matched rule's definition inline when a mechanical rule (or a
    rule-sourced pending suggestion) is involved — the row→rule cross-reference.
    """
    step = _txt(row.get("category_update_step"))
    reason = _txt(row.get("category_update_reason"))
    cur = f"{_txt(row.get('pfc_primary'))} / {_txt(row.get('pfc_detailed'))}"
    details = _rule_details(rules_bridge.tables_sig())

    if step:
        badge = PROVENANCE_BADGES.get(step, step)
        orig = (f"{_txt(row.get('original_pf_primary'))} / "
                f"{_txt(row.get('original_pf_detailed'))}")
        conf = _txt(row.get("category_update_confidence"))
        line = (f"**Why this category:** {badge} {md_code(reason)} changed Plaid's "
                f"`{orig}` to `{cur}`")
        if conf:
            line += f" (confidence {conf})"
        if step == "manual":
            line += " — revoke it from the Overrides tab."
        st.markdown(line)
        _rule_hint(details.get(reason))
    else:
        st.markdown(f"**Why this category:** Plaid default `{cur}` — "
                    "never changed by the pipeline.")

    if bool(row.get("review_pending")):
        sugg = (f"{_txt(row.get('review_primary'))} / "
                f"{_txt(row.get('review_detailed'))}")
        src = _txt(row.get("review_source"))
        why = _txt(row.get("review_reason"))
        st.markdown(f"**Pending suggestion** ({src}): `{sugg}` — {md_text(why)}. "
                    "Decide it in Review.")
        _rule_hint(details.get(why))


def _rule_hint(rule: dict | None) -> None:
    if not rule:
        return
    st.caption(f"↳ rule {md_code(rule['rule_id'])} ({rule['kind']}, {rule['origin']}, "
               f"trust={rule['trust']}): pattern {md_code(rule['pattern'])} → "
               f"`{rule['primary']} / {rule['detailed']}` — full tables in the "
               "Rules tab.")


def fix_categorization(*, row, label: str, key: str,
                       default_scope: str = "transaction", expanded: bool = False) -> None:
    """Expander: provenance explainer + the two fix paths.

    The PRIMARY action is the sticky override intent; the report queue is a
    deliberately-secondary "note to self" that never changes records.
    """
    with st.expander(f"Fix categorization — {md_text(label)}", expanded=expanded):
        provenance_explain(row)
        st.divider()
        t_re, t_rep = st.tabs(["Override category",
                               "Note for triage"])
        with t_re:
            recategorize_form(row=row, key=key, default_scope=default_scope)
        with t_rep:
            original = {"tier1": row.get("tier1"), "tier2": row.get("tier2"),
                        "pfc_detailed": row.get("pfc_detailed"),
                        "merchant_name": row.get("merchant")}
            correction_form(
                scope=default_scope, original=original,
                target={"label": label, "transaction_id": str(row.get("transaction_id")),
                        "merchant": str(row.get("merchant"))},
                key=key, wrap=False,
            )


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
        st.caption(f"Recategorize unavailable: {err}")
        return
    raw = raw_record(row.get("transaction_id"))
    if raw is None:
        st.caption("Raw record not found in the archive — reload data and retry.")
        return
    pfc = raw.get("personal_finance_category") or {}
    cur_p, cur_d = pfc.get("primary"), pfc.get("detailed")
    primaries, detailed_map = manual_edits.taxonomy()
    st.caption(f"Current: {category_pair(cur_p, cur_d)}. An override shows here at once, is written "
               "into the store by the next categorize run, and holds until you revoke it.")
    c1, c2 = st.columns(2)
    p = c1.selectbox("Primary", primaries,
                     index=primaries.index(cur_p) if cur_p in primaries else 0,
                     format_func=humanize_atom, key=f"rc_p_{key}")
    details = detailed_map[p]
    d = c2.selectbox("Detailed", details,
                     index=details.index(cur_d) if cur_d in details else 0,
                     format_func=lambda d: humanize_atom(d.removeprefix(p + "_")) or humanize_atom(d),
                     key=f"rc_d_{key}")
    merchant = raw.get("merchant_name") or row.get("merchant") or "this merchant"
    has_merchant = bool(raw.get("merchant_entity_id") or raw.get("merchant_name"))
    # Plaid names no merchant on these rows, so only the description can generalize.
    scopes = ["transaction", "merchant", "description"] if has_merchant \
        else ["transaction", "description"]
    amount = money_cents(float(raw.get("amount") or 0)).replace("$", "\\$")
    labels = {"transaction": f"just this transaction ({row.get('date_resolved')}, {amount})",
              "merchant": f"every transaction from “{md_text(merchant)}”",
              "description": "every transaction whose description contains…"}
    scope = st.radio(
        "Apply to", scopes, horizontal=True, format_func=labels.get, key=f"rc_s_{key}",
        index=scopes.index(default_scope) if default_scope in scopes else 0)
    phrase = _description_rule(raw, d, key) if scope == "description" else None
    note = st.text_input("Note (why?)", key=f"rc_n_{key}")
    if st.button("Save edit", key=f"rc_b_{key}", type="primary"):
        records = all_raw_records()
        sources = merchant_merge.representatives(raw, records) if scope == "merchant" else [raw]
        try:
            edits = [manual_edits.build_edit(r, scope=scope, primary=p, detailed=d, note=note,
                                             phrase=phrase) for r in sources]
            if all(_detailed(r) == d for r in manual_edits.covered_records(edits, records)):
                st.warning("Everything this covers already has that category. Nothing to save.")
                return
        except (ValueError, OSError) as e:
            st.error(f"Could not save: {e}")
            return
        save_and_rerun(lambda: manual_edits.append(edits),
                       f"Override saved: {humanize_atom(d)}. Revoke it from Overrides.")


def save_and_rerun(write: Callable[[], object], done: str, *, after: Callable[[], object] | None = None) -> None:
    """Run a write to the edit log. On success confirm it and rerun, so every figure on the
    page includes it; on failure say why and leave the form as it was."""
    try:
        write()
    except (ValueError, OSError) as e:
        st.error(f"Could not save: {e}")
        return
    if after:
        after()
    st.toast(done)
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
        st.caption("No transaction matches. Use at least four letters from the description.")
        return phrase
    changing = [r for r in hits if _detailed(r) != detailed]
    payees = {manual_edits.normalize_phrase(r.get("merchant_name") or r.get("name") or "")
              for r in hits}
    st.caption(f"{len(hits)} transactions match across {len(payees)} "
               f"{'payee' if len(payees) == 1 else 'payees'}; "
               f"{len(changing)} would change category.")
    preview = pd.DataFrame([{
        "Date": r.get("authorized_date") or r.get("date"),
        "Amount": r.get("amount"),
        "Description": r.get("name"),
        "Merchant": r.get("merchant_name") or "",
        "Current category": humanize_atom(_detailed(r)).capitalize(),
        "Changes": _detailed(r) != detailed,
    } for r in hits]).sort_values("Date", ascending=False)
    st.dataframe(preview.style.format({"Amount": money_cents}), hide_index=True,
                 width="stretch", height=table_height(len(preview), 8))
    return phrase


def correction_form(*, scope: str, original: dict, target: dict, key: str,
                    wrap: bool = True) -> None:
    """Form to flag a miscategorization → appends to the corrections queue.

    Never edits records: it captures original + suggested diff for triage. PFC category
    fixes are better made via ``recategorize_form`` (a sticky, replayed intent); this
    report path remains for merchant-name and tier/taxonomy fixes. ``wrap=False`` skips
    the expander (for callers already inside one — Streamlit can't nest them).
    """
    if wrap:
        with st.expander(f"Flag a categorization problem — {md_text(target.get('label', scope))}"):
            _correction_form_body(scope=scope, original=original, target=target, key=key)
    else:
        _correction_form_body(scope=scope, original=original, target=target, key=key)


def _correction_form_body(*, scope: str, original: dict, target: dict, key: str) -> None:
    st.caption(
        "This does **not** change any records. It adds a suggested diff to the "
        "corrections report so you can triage upstream (collector) vs local "
        "(taxonomy) fixes."
    )
    with st.form(f"corr_{key}", clear_on_submit=True):
        c1, c2 = st.columns(2)
        new_tier1 = c1.text_input("tier1 →", value=original.get("tier1", ""))
        new_tier2 = c2.text_input("tier2 →", value=original.get("tier2", ""))
        new_atom = c1.text_input("pfc_detailed →", value=original.get("pfc_detailed", ""))
        new_merch = c2.text_input("merchant_name →", value=original.get("merchant_name", ""))
        note = st.text_input("Note (why is it wrong?)")

        suggestion = {}
        for fld, val in (("tier1", new_tier1), ("tier2", new_tier2),
                         ("pfc_detailed", new_atom), ("merchant_name", new_merch)):
            if val and str(val) != str(original.get(fld, "")):
                suggestion[fld] = val

        layer = st.radio(
            "Fix belongs to", [None, *corr.LAYERS], horizontal=True, key=f"corr_layer_{key}",
            format_func=lambda L: f"{L} — {corr.LAYERS[L]}" if L else "auto — from the fields changed",
        )
        submitted = st.form_submit_button("Add to corrections report")
        if submitted:
            if not suggestion:
                st.warning("Change at least one field to record a correction.")
            else:
                corr.add_correction(scope=scope, target=target, original=original,
                                    suggestion=suggestion, layer=layer, note=note)
                st.success("Noted for triage (Overrides tab → Triage notes).")
