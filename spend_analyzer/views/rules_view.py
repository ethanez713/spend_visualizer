"""Rules: every place a category gets decided, read-only.

The transformer's pattern rules and what each one catches, its merchant memory, and the
optional converter's budget mapping, which is a separate taxonomy for the Google Sheet.
Changing a rule stays a code edit in the project that owns it (see ``rules_bridge``).
"""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

import rules_bridge
import ui
from ui.bar import Bar
from viz import category_name, category_pair, md_text, money_cents, plural, short_day, usd

_KINDS = {"pos_prefix": "prefix", "website": "website", "keyword": "keyword"}
_DOES = {"auto": "sets", "flag": "asks"}
PICK_KEY = "_rule_shown"


@st.cache_data(show_spinner="Matching charges to rules")
def _scan(sig: tuple) -> dict:
    return rules_bridge.match_scan()


@st.cache_data(show_spinner=False)
def _rules(sig: tuple) -> list[dict]:
    return rules_bridge.transformer_rules()


@st.cache_data(show_spinner=False)
def _memory(sig: tuple) -> list[dict]:
    return rules_bridge.merchant_memory_entries()


@st.cache_data(show_spinner=False)
def _converter(sig: tuple) -> dict | None:
    return rules_bridge.converter_rules()


def table_of_rules(df: pd.DataFrame) -> list[dict]:
    """Every rule with what it matches: the pattern tables in the order they are tried,
    then each shop learned."""
    sig = rules_bridge.tables_sig()
    scan = _scan(sig)
    applied, flagged = _provenance_counts(df)
    out = [{"id": r["rule_id"], "kind": _KINDS.get(r["kind"], r["kind"]), "matches": r["pattern"], "category": category_pair(r["primary"], r["detailed"]), "does": _DOES.get(r["trust"], r["trust"]),
            "origin": r["origin"], "now": len(scan["by_rule"].get(r["rule_id"], [])), "applied": int(applied.get(r["rule_id"], 0)), "asking": int(flagged.get(r["rule_id"], 0))} for r in _rules(sig)]
    return out + [{"id": e["key"], "kind": "learned", "matches": _shop(e, df), "category": category_pair(e["primary"], e["detailed"]), "does": "sets" if e["key"].startswith("ent:") else "asks", "origin": "learned",
                   "now": scan["by_memory_key"].get(e["key"], 0), "applied": None, "asking": None} for e in _memory(sig)]


def _shop(entry: dict, df: pd.DataFrame) -> str:
    """The shop's name where the archive has one for its id."""
    named = df.loc[df["merchant_id"] == entry["merchant"], "merchant"]
    return str(named.iloc[0]) if len(named) else entry["merchant"]


def render(df: pd.DataFrame, bar: Bar) -> None:
    bar.title("Rules")
    find = bar.find("rules_find").strip().lower()
    with st.container(key="content"):
        err = rules_bridge.status()
        if err:
            ui.attention("The rule tables are not available", err, tone="bad")
        else:
            rules = [r for r in table_of_rules(df) if not find or find in f"{r['matches']} {r['category']} {r['kind']}".lower()]
            left, right = st.columns([3, 2])
            with left:
                _patterns([r for r in rules if r["kind"] != "learned"])
                _learned([r for r in rules if r["kind"] == "learned"])
            with right:
                _caught(rules, _scan(rules_bridge.tables_sig()), bar.archive_end)
        _converter_tables(_converter(rules_bridge.tables_sig()), df)


def _provenance_counts(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """(applied-now, flag-pending) row counts per rule_id from the cube."""
    empty = pd.Series(dtype=int)
    if "category_update_reason" not in df.columns:
        return empty, empty
    applied = (df[df["category_update_step"] == "mechanical"]
               ["category_update_reason"].value_counts())
    flagged = (df[df["review_pending"] & (df["review_source"] == "mechanical")]
               ["review_reason"].value_counts())
    return applied, flagged


def _pick(event: dict) -> None:
    if event["type"] == "pick":
        st.session_state[PICK_KEY] = event["id"]


def _count(n: int | None) -> dict | str:
    return "" if n is None else ui.cell(f"{n:,}", tone="" if n else "muted", s=n)


def _patterns(rules: list[dict]) -> None:
    with ui.panel("rules_patterns", "Pattern rules", f"{plural(len(rules), 'rule')}, first match wins, after learned shops"):
        ui.table("rules_table", [ui.col("kind", "Kind", 70), ui.col("matches", "Matches", None, min=130), ui.col("category", "Category", 200), ui.col("does", "Does", 52, tip="Sets the category, or asks on Suggestions."),
                                 ui.col("origin", "From", 72), ui.col("now", "Now", 52, "r", tip="Charges it matches today."), ui.col("applied", "Set", 48, "r", tip="Charges whose category it set."),
                                 ui.col("asking", "Asking", 58, "r", tip="Charges with its suggestion waiting.")],
                 [{"id": r["id"], "name": r["matches"], "c": {"kind": r["kind"], "matches": ui.cell(r["matches"], bold=True), "category": r["category"], "does": r["does"], "origin": ui.cell(r["origin"], tone="muted"),
                                                              "now": _count(r["now"]), "applied": _count(r["applied"]), "asking": _count(r["asking"])}} for r in rules],
                 pick=True, picked=st.session_state.get(PICK_KEY), label="Pattern rules", maxh=420, on_event=_pick)


def _learned(rules: list[dict]) -> None:
    with ui.panel("rules_learned", "Learned shops", plural(len(rules), "shop")):
        ui.table("rules_memory", [ui.col("matches", "Shop", None, min=150), ui.col("by", "Known by", 80), ui.col("category", "Category", 220), ui.col("does", "Does", 52), ui.col("now", "Now", 52, "r")],
                 [{"id": r["id"], "name": r["matches"], "c": {"matches": ui.cell(r["matches"], bold=True), "by": "name" if r["id"].startswith("name:") else "bank id", "category": r["category"], "does": r["does"], "now": _count(r["now"])}}
                  for r in rules], label="Learned shops", maxh=320, empty="None learned yet")


def _caught(rules: list[dict], scan: dict, newest: date) -> None:
    """The charges the picked rule matches; to begin with, the rule that matches most."""
    by_rule = scan["by_rule"]
    names = {r["id"]: r["matches"] for r in rules if r["kind"] != "learned"} | {"memory:entity_id": "Learned shops, by bank id", "memory:name": "Learned shops, by name"}
    busy = sorted((k for k in names if by_rule.get(k)), key=lambda k: -len(by_rule[k]))
    picked = st.session_state.get(PICK_KEY)
    picked = picked if picked in names else (busy[0] if busy else None)
    rows = by_rule.get(picked, []) if picked else []
    with ui.panel("rules_caught", names.get(picked, "Charges matched"), f"{len(rows):,}, {usd(sum(float(r['amount'] or 0) for r in rows))}" if rows else "") as panel:
        if len(busy) > 1:
            with panel.tools.popover("Other", key=f"rules_other_{picked}"):
                for k in busy[:12]:
                    st.button(f"{md_text(names[k])} {len(by_rule[k]):,}", key=f"rules_see_{k}", type="tertiary", on_click=st.session_state.__setitem__, args=(PICK_KEY, k))
        ui.table("rules_rows", [ui.col("date", "Date", 70), ui.col("text", "Description", None, min=120), ui.col("amount", "Amount", 82, "r"), ui.col("now", "Category", 170)],
                 [{"id": str(r["transaction_id"]), "c": {"date": ui.cell(short_day(r["date"], newest), s=str(r["date"])), "text": r["description"], "amount": ui.cell(money_cents(float(r["amount"] or 0)), s=float(r["amount"] or 0)),
                                                         "now": category_pair(*r["current category"].split(" / ", 1))}} for r in rows], label="Charges matched", rh=27, maxh=776, empty="Matches no charge today")


def _converter_tables(conv: dict | None, df: pd.DataFrame) -> None:
    if conv is None:
        with ui.panel("rules_sheet", "Google Sheet mapping"):
            ui.note("No converter is set up. SPEND_VISUALIZER_CONVERTER or converter_root in the data folder points to one.")
        return
    primary, detailed = df["pfc_primary"].value_counts(), df["pfc_detailed"].value_counts()

    def mapped(key: str, title: str, note: str, rows: list[tuple[str, str, int]], first: str, last: str) -> None:
        with ui.panel(key, title, note):
            ui.table(f"{key}_rows", [ui.col("a", first, None, min=140), ui.col("b", last, 170), ui.col("n", "Now", 56, "r")],
                     [{"id": f"{i}", "c": {"a": a, "b": b, "n": _count(n)}} for i, (a, b, n) in enumerate(rows)], label=title, rh=27, maxh=300)

    with ui.panel("rules_sheet", "Google Sheet mapping", conv["path"]):
        ui.table("rules_pinned", [ui.col("line", "Budget line", 190), ui.col("words", "Description has any of", None, min=260, wrap=True)],
                 [{"id": str(i), "c": {"line": ui.cell(category_name(c), bold=True), "words": ", ".join(words)}} for i, (c, words) in enumerate(conv["pinned"])], label="Pinned descriptions", rh=27, maxh=300, empty="No pinned descriptions")
    a, b, c = st.columns(3)
    with a:
        mapped("rules_detailed", "Bank subcategory to budget line", "tried first", [(k, v, int(detailed.get(k, 0))) for k, v in conv["detailed_map"].items()], "Bank subcategory", "Budget line")
    with b:
        mapped("rules_primary", "Bank category to budget line", "the fallback", [(k, v, int(primary.get(k, 0))) for k, v in conv["primary_map"].items()], "Bank category", "Budget line")
    with c:
        mapped("rules_dropped", "Never reaches the Sheet", "", [(p, "category", int(primary.get(p, 0))) for p in conv["drop_primary"]] + [(d, "subcategory", int(detailed.get(d, 0))) for d in conv["drop_detailed"]], "Bank code", "Level")
