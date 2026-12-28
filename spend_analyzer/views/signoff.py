"""Review: confirm the budget line of every new charge, a shop at a time or a budget line at
a time.

A wrong charge is fixed in place; saving writes a transaction-scope budget edit, signing off
writes one ``budget_review`` intent for the charges confirmed (see ``signoff``), and a rule
for a whole shop is written only while its box is ticked. Ignores the filters of the other
pages: a charge outside their period still needs an answer.
"""
from __future__ import annotations

import functools
from collections import Counter
from datetime import date

import pandas as pd
import streamlit as st

import budget_edits
import manual_edits
import page_nav
import signoff
import ui
from budget_model import explain as explain_budget_model, load_budget_model
from budget_table import known_categories
from config_io import Budget
from periods import add_months, month_start
from ui.bar import Bar
from ui.dialogs import close, dialog
from viz import category_name, first_names, md_text, money_cents, net_amount, num, plural, provenance_why, short_day, usd
from views._widgets import all_raw_records, raw_record, save_and_rerun

CHANGED_GROUP = "Changed since you signed off"
DECIDE_GROUP = "Needs a budget decision"
OFFERS_KEY = "so_offers"
DRAFT_KEY = "so_draft"
SHOP_KEY = "so_shop"
GROUP_KEY = "so_group"
PLACE_KEY = "_so_place"
LAST_KEY = "_so_last"
MODES = ["Shops", "Every charge"]
SHOWN = ["To review", "Past charges"]
ROWS_KEY = "so_rows"
# A group longer than this is signed off only once it has been scrolled through.
SEEN_ROWS = 20
CHOICES = 4
SPARK_MONTHS = 10


def queue(df: pd.DataFrame) -> pd.DataFrame:
    """The rows still to review (new or changed since sign-off)."""
    if manual_edits.status() is not None:
        return df.iloc[0:0]
    rows = signoff.states(df, signoff.load_entries(), signoff.pending_parents(all_raw_records()),
                          load_budget_model().needs_decision)
    return rows[rows["review_state"] != signoff.REVIEWED]


def render(df: pd.DataFrame, todo: pd.DataFrame, budget: Budget, bar: Bar) -> None:
    bar.title("Review")
    err = manual_edits.status()
    if err:
        with st.container(key="content"):
            ui.attention("Review is not available", err, tone="bad")
        return
    entries = signoff.load_entries()
    todo = todo.assign(shop=_shop_ids(todo))
    _top(df, todo, entries, bar)
    with st.container(key="content"):
        current = budget_edits.resolve(entries)
        categories = dict(zip(df["transaction_id"], df["budget_cat"]))
        _offers(df, current, categories)
        if todo.empty:
            ui.attention("All signed off", "New charges appear here after the next fetch.")
        else:
            page = _Page(df, todo, budget, entries, bar.archive_end)
            if (st.session_state.get("so_mode") or MODES[0]) == MODES[0]:
                page.shops()
            else:
                page.groups()
        edits_by_id = {e.get("id"): e for e in entries if e.get("action") == budget_edits.ACTION}
        left, right = (st.container(), st.container()) if todo.empty else st.columns([3, 2])
        with left:
            _batch_rules(todo, edits_by_id, known_categories(budget, df["budget_cat"].dropna().unique()))
            _suggestions(df, current, categories)
        with right:
            _recent(entries)


def _shop_ids(rows: pd.DataFrame) -> pd.Series:
    """The merchant, or the description where the bank names none."""
    ids = rows["merchant_id"].fillna("").astype(str)
    return ids.where(~ids.isin(["", "unknown"]), "text:" + rows["name"].fillna("").astype(str))


def _top(df: pd.DataFrame, todo: pd.DataFrame, entries: list[dict], bar: Bar) -> None:
    scope = df[signoff.in_scope(df, load_budget_model().needs_decision)]
    total = max(_shop_ids(scope).nunique(), todo["shop"].nunique())
    done = total - todo["shop"].nunique()
    text = f"{done:,} of {total:,} shops, " + (f"{plural(len(todo), 'charge')} left, {usd(todo['amount'].sum())}" if len(todo) else "nothing left")
    with bar.box.container(key="so_progress"):
        ui.progress(done, total, "Shops signed off")
    bar.box.html(f'<span class="barnote">{text}</span>', width="content")
    bar.box.segmented_control("Review by", MODES, default=MODES[0], required=True, key="so_mode", label_visibility="collapsed", persist_state="session")
    if not signoff.has_any(entries):
        covered = signoff.baseline(df, signoff.manifest_path(), load_budget_model().needs_decision)
        if covered and bar.box.button(f"Mark {len(covered):,} from old Sheets", key="so_baseline",
                                      help="These charges went out in the monthly Sheets and were reviewed there."):
            save_and_rerun(lambda: signoff.append([signoff.build_signoff(
                covered, note="the rows the Google Sheets covered", source="ui-baseline")]), f"Signed off {plural(len(covered), 'charge')}.")
    if bar.box.button("Undo", key="so_undo_last", disabled=not _undoable(entries), help="Takes back the last sign-off and the changes saved with it"):
        _undo(entries)
        st.rerun()


def _recent_signoffs(entries: list[dict]) -> list[dict]:
    revoked = {e.get("revokes") for e in entries if e.get("action") == "revoke"}
    return [e for e in entries if e.get("action") == signoff.ACTION and e.get("id") not in revoked][::-1]


def _undoable(entries: list[dict]) -> list[str]:
    """What Undo takes back: all that the last accept wrote, else the last sign-off."""
    revoked = {e.get("revokes") for e in entries if e.get("action") == "revoke"}
    last = [i for i in st.session_state.get(LAST_KEY) or [] if i not in revoked]
    return last or [e["id"] for e in _recent_signoffs(entries)[:1]]


def _undo(entries: list[dict]) -> None:
    ids = _undoable(entries)
    if not ids:
        return
    try:
        for i in ids:
            manual_edits.revoke(i, note="undone from Review")
    except (ValueError, OSError) as e:
        st.toast(md_text(f"Could not undo: {e}"))
        return
    st.session_state[LAST_KEY] = []
    st.toast("Undone. The charges are back in review.")


def _groups(todo: pd.DataFrame) -> list[tuple[str, pd.DataFrame]]:
    changed = todo[todo["review_state"] == signoff.CHANGED]
    new = todo[todo["review_state"] == signoff.NEW]
    groups = [(CHANGED_GROUP, changed)] if not changed.empty else []
    for category in sorted(new["budget_cat"].dropna().unique()):
        groups.append((category, new[new["budget_cat"] == category]))
    undecided = new[new["budget_cat"].isna()]
    if not undecided.empty:
        groups.append((DECIDE_GROUP, undecided))
    return [(label, rows.sort_values("date_resolved", kind="stable")) for label, rows in groups]


def _why(row, edits_by_id: dict) -> str:
    source = row.get("budget_source") or ""
    if source == "edit":
        edit = edits_by_id.get(row.get("budget_edit_id"), {})
        scope = edit.get("scope", "transaction")
        if scope == "description":
            return f"your rule: description has {edit.get('match', {}).get('description_contains', '')}"
        return "your merchant rule" if scope == "merchant" else "your edit"
    if source.startswith("pinned:"):
        return f"pinned rule {source.removeprefix('pinned:')}"
    if source == "atom":
        return "budget code rule"
    if source == "transfer":
        return "payment-app income"
    return provenance_why(row.get("category_update_step"), row.get("category_update_reason"),
                          _true(row.get("review_pending"))) or "bank category"


def _true(value) -> bool:
    return bool(value) and not pd.isna(value)


def _flags(row, counts) -> str:
    flags = []
    if _true(row.get("pending")):
        flags.append("pending")
    if signoff.differs_from_history(row["budget_cat"], counts):
        flags.append(f"usually {category_name(counts.most_common(1)[0][0])}")
    if _true(row.get("review_pending")):
        flags.append("has a suggestion")
    return ", ".join(flags)


def _grid(rows: pd.DataFrame, history: dict, edits_by_id: dict) -> pd.DataFrame:
    grid = pd.DataFrame({
        "transaction_id": rows["transaction_id"].astype(str),
        "person": rows["person"].fillna(""),
        "date": rows["date_resolved"].astype(str),
        "description": rows["merchant"].fillna(rows["name"]).fillna(""),
        "text": rows["name"].fillna(rows["merchant"]).fillna(""),
        "amount": rows["amount"].astype(float),
        "account": rows["account_name"].fillna(""),
        "category": rows["budget_cat"].map(signoff.category_label),
        "note": rows["budget_note"].fillna(""),
        "was": rows["reviewed_as"].map(lambda c: "" if c is None else signoff.category_label(c)),
        "history": [signoff.history_label(history.get(m)) for m in rows["merchant_id"]],
        "why": [_why(r, edits_by_id) for _, r in rows.iterrows()],
        "flags": [_flags(r, history.get(r["merchant_id"])) for _, r in rows.iterrows()],
    })
    return grid.reset_index(drop=True)


@functools.lru_cache(maxsize=1)
def _explanation() -> str:
    return explain_budget_model().replace("`", "").replace("**", "")


class _Page:
    def __init__(self, df: pd.DataFrame, todo: pd.DataFrame, budget: Budget, entries: list[dict], newest: date) -> None:
        self.df, self.todo, self.entries, self.newest = df, todo, entries, newest
        self.options = [*known_categories(budget, df["budget_cat"].dropna().unique()), signoff.NOT_IN_BUDGET]
        self.labels = {c: category_name(c) for c in self.options}
        self.edits_by_id = {e.get("id"): e for e in entries if e.get("action") == budget_edits.ACTION}
        self.history = signoff.merchant_history(df, exclude=set(todo["transaction_id"]))
        self.people = first_names(df["person"].dropna().unique())

    # -- a shop at a time ---------------------------------------------------
    def shops(self) -> None:
        shops = self._shop_list()
        order = list(shops.index)
        shop = st.session_state.get(SHOP_KEY)
        if shop not in order:
            shop = order[min(st.session_state.get(PLACE_KEY, 0), len(order) - 1)]
        st.session_state[SHOP_KEY], st.session_state[PLACE_KEY] = shop, order.index(shop)
        rows = self.todo[self.todo["shop"] == shop].sort_values("date_resolved", ascending=False, kind="stable")
        if st.session_state.get("_so_ticks_for") != shop:
            st.session_state["_so_ticks_for"] = shop
            ui.set_checked(ROWS_KEY, rows["transaction_id"].astype(str).tolist())
        left, right = st.columns([432, 788])
        with left:
            self._shop_table(shops, shop)
        with right:
            self._pad(shop, rows, order)
            self._charges(rows, f"shop:{shop}", check=True)

    def _shop_list(self) -> pd.DataFrame:
        g = self.todo.groupby("shop")
        out = g.agg(name=("merchant", "first"), text=("name", "first"), count=("amount", "size"), spent=("amount", "sum"),
                    tier1=("tier1", _most), tier2=("tier2", _most), changed=("review_state", lambda s: int((s == signoff.CHANGED).sum())),
                    undecided=("budget_cat", lambda s: int(s.isna().sum())))
        out["name"] = out["name"].fillna(out["text"])
        return out.sort_values(["count", "spent"], ascending=False, kind="stable")

    def _shop_table(self, shops: pd.DataFrame, shop: str) -> None:
        def pick(event: dict) -> None:
            if event["type"] == "pick":
                st.session_state[SHOP_KEY] = event["id"]

        def about(row) -> dict:
            if row["changed"]:
                return ui.cell("changed", tone="bad", tip=f"{plural(row['changed'], 'charge')} moved to another line after you signed off")
            if row["undecided"]:
                return ui.cell("needs a decision", tone="accent", tip="Money through a payment app stays out of the budget until you say what it was")
            first, second = category_name(row["tier1"] or ""), category_name(row["tier2"] or "")
            return ui.cell(first if not second or first.lower() == second.lower() else f"{first}, {second.lower()}")

        top = shops["count"].head(10).sum() / max(shops["count"].sum(), 1)
        with ui.panel("so_shops", "Shops, most charges first", f"top 10 = {top:.0%}" if len(shops) > 10 else plural(len(shops), "shop"), stretch=True):
            ui.table("so_shop_pick", [ui.col("rank", "", 34, "r", sort=False), ui.col("name", "Shop", None, min=100), ui.col("count", "Count", 48, "r"), ui.col("spent", "Spent", 58, "r"),
                                      ui.col("says", "Category", None, min=64)],
                     [{"id": i, "name": str(r["name"]), "c": {"rank": ui.cell(str(n), tone="muted"), "name": ui.cell(r["name"], bold=i == shop), "count": f"{r['count']:,}",
                                                               "spent": ui.cell(num(r["spent"]), tone="muted", s=float(r["spent"])), "says": about(r)}}
                      for n, (i, r) in enumerate(shops.iterrows(), 1)], pick=True, picked=shop, follow=True, label="Shops to review", maxh=812, on_event=pick)

    def _pad(self, shop: str, rows: pd.DataFrame, order: list[str]) -> None:
        now = _most(rows["budget_cat"].map(signoff.category_label))
        first = rows.iloc[0]
        ids = rows["transaction_id"].astype(str).tolist()
        ticked = [i for i in ui.checked(ROWS_KEY) if i in set(ids)]
        record = raw_record(first["transaction_id"]) or {}
        named = bool(record.get("merchant_entity_id") or record.get("merchant_name"))
        past = self.history.get(first["merchant_id"]) if not shop.startswith("text:") else None
        everyone = rows["person"].map(self.people).value_counts()
        start = add_months(month_start(self.newest), 1 - SPARK_MONTHS)
        months = [f"{add_months(start, i):%Y-%m}" for i in range(SPARK_MONTHS)]
        same_shop = self.df[self.df["merchant_id"] == first["merchant_id"]] if past or named else rows
        by_month = same_shop.groupby("month")["amount"].sum()
        notes = []
        if past:
            notes.append(f"Earlier charges: {', '.join(f'{category_name(c)} {n}' for c, n in past.most_common(3))}")
        changed = rows[rows["review_state"] == signoff.CHANGED]
        if len(changed):
            notes.append(f"{plural(len(changed), 'charge')} signed off as {category_name(signoff.category_label(changed['reviewed_as'].iloc[0]))} moved since")
        draft = st.session_state.get(DRAFT_KEY) or {}
        own = sum("category" in draft.get(i, {}) for i in ids)
        if own:
            notes.append(f"{plural(own, 'charge')} below set by itself keeps its own line" if own == 1 else f"{own} charges below set one by one keep their own line")
        with st.container(key="panel_so_pad", gap=None):
            ui.keypad("so_pad", functools.partial(self._on_pad, order), shop=shop, turn=st.session_state.get("_so_turn", 0), name=str(first["merchant"] or first["name"]), descriptor=str(first["name"] or ""),
                      now=now, out=signoff.NOT_IN_BUDGET, choices=self._choices(now, past, rows), options=self.options, labels=self.labels, rules=named,
                      sign=f"Sign off all {len(ids):,}" if len(ticked) == len(ids) else f"Sign off {len(ticked):,} of {len(ids):,}",
                      facts=[[f"{len(ids):,}", "charge" if len(ids) == 1 else "charges"], [usd(rows["amount"].sum()), "spent"], [money_cents(rows["amount"].mean()), "average"],
                             [short_day(rows["date_resolved"].min(), self.newest), "first"], [short_day(rows["date_resolved"].max(), self.newest), "last"],
                             [", ".join(f"{p} {n}" for p, n in everyone.items()) or "\u2013", "who"]],
                      spark=[round(max(0.0, float(by_month.get(m, 0.0))), 2) for m in months], notes=notes)

    def _choices(self, now: str, past: Counter | None, rows: pd.DataFrame) -> list[str]:
        """The line it has, then the likeliest others, then out of the budget."""
        likely = [now, *(c for c, _ in (past or Counter()).most_common()), *self.df["budget_cat"].dropna().value_counts().index]
        kept = [c for c in dict.fromkeys(likely) if c != signoff.NOT_IN_BUDGET and c in self.options][:CHOICES]
        return [*kept, signoff.NOT_IN_BUDGET]

    def _on_pad(self, order: list[str], event: dict) -> None:
        place = st.session_state.get(PLACE_KEY, 0)
        if event["type"] in ("skip", "move"):
            by = event.get("by", 1)
            st.session_state[SHOP_KEY] = order[(place + by) % len(order)]
        elif event["type"] == "undo":
            _undo(self.entries)
        elif event["type"] == "accept" and event["shop"] == st.session_state.get(SHOP_KEY):
            self._accept(event)

    def _accept(self, event: dict) -> None:
        rows = self.todo[self.todo["shop"] == event["shop"]]
        ids = set(ui.checked(ROWS_KEY)) & set(rows["transaction_id"].astype(str))
        rows = rows[rows["transaction_id"].astype(str).isin(ids)]
        choice = event["choice"]
        if rows.empty:
            st.toast("Tick at least one charge first.")
            return
        if choice not in self.options:
            st.toast("Choose a budget line first.")
            return
        before = _grid(rows, self.history, self.edits_by_id)
        after = _with_draft(before, everything_else=choice)
        moved = after["category"].ne(before["category"]) & after["category"].eq(choice)
        rules, extra = [], []
        if event["same"] and moved.any():
            records = all_raw_records()
            record = raw_record(before.loc[moved, "transaction_id"].iloc[0])
            rules = signoff.merchant_rules(record, records, choice) if record else []
            moves = signoff.rule_preview(rules, budget_edits.resolve(self.entries), records, dict(zip(self.df["transaction_id"], self.df["budget_cat"])))
            # What the rule itself moves needs no edit of its own.
            after.loc[moved & after["transaction_id"].isin(moves), "category"] = before["category"]
            extra = [i for i in moves if i not in ids]
        final = _with_draft(before, everything_else=choice)
        try:
            intents = [*signoff.edits_from_grid(before, after, raw_record), *rules]
            if event["sign"]:
                intents.append(signoff.build_signoff(_final(final)))
        except (ValueError, OSError) as e:
            st.toast(md_text(f"Could not save: {e}"))
            return
        done = f"{rows['merchant'].iloc[0]}: {plural(len(rows), 'charge')} {'signed off' if event['sign'] else 'saved'} as {category_name(choice)}"
        if extra:
            only = [*signoff.edits_from_grid(before, final, raw_record), *(i for i in intents if i.get("action") == signoff.ACTION)]
            confirm_rule(str(rows["merchant"].iloc[0]), choice, extra, intents, only, done, sorted(ids))
            return
        _commit(intents, done, sorted(ids))

    # -- a budget line at a time ------------------------------------------------
    def groups(self) -> None:
        groups = dict(_groups(self.todo))
        label = st.session_state.get(GROUP_KEY)
        if label not in groups:
            label = st.session_state[GROUP_KEY] = next(iter(groups))
        rows = groups[label]

        def pick(event: dict) -> None:
            if event["type"] == "pick":
                st.session_state[GROUP_KEY] = event["id"]

        left, right = st.columns([432, 788])
        with left, ui.panel("so_groups", "By budget line", plural(len(groups), "group"), stretch=True):
            ui.table("so_group_pick", [ui.col("name", "Budget line", None, min=130), ui.col("count", "Charges", 74, "r"), ui.col("spent", "Spent", 76, "r")],
                     [{"id": name, "name": name, "c": {"name": ui.cell(category_name(name), tone={CHANGED_GROUP: "bad", DECIDE_GROUP: "accent"}.get(name, "")),
                                                       "count": f"{len(r):,}", "spent": ui.cell(num(r["amount"].sum()), s=float(r["amount"].sum()))}} for name, r in groups.items()],
                     pick=True, picked=label, label="Groups to review", on_event=pick)
        with right:
            self._charges(rows, f"group:{label}", check=False, title=category_name(label), controls=label)

    def _charges(self, rows: pd.DataFrame, part: str, *, check: bool, title: str = "Charges", controls: str = "") -> None:
        before = _grid(rows, self.history, self.edits_by_id)
        after = _with_draft(before)
        dirty = int((after[["category", "note"]] != before[["category", "note"]]).any(axis=1).sum())
        shown = st.session_state.get("so_shown") or SHOWN[0]
        with ui.panel("so_charges", title, f"{len(rows):,}, {money_cents(float(rows['amount'].sum()))}", stretch=True) as panel:
            panel.tools.segmented_control("Show", SHOWN, default=SHOWN[0], required=True, key="so_shown", label_visibility="collapsed", persist_state="session")
            if controls or dirty:
                self._controls(before, after, dirty, controls)
            if shown == SHOWN[1]:
                self._past(rows)
            else:
                self._editor(rows, before, after, check, bool(controls))
        if controls == DECIDE_GROUP:
            ui.note("Money through a payment app stays out of the budget until you give it a line, for example your share of a dinner someone paid for.")

    def _controls(self, before: pd.DataFrame, after: pd.DataFrame, dirty: int, group: str) -> None:
        with st.container(key="pad_so_controls", horizontal=True, vertical_alignment="center", gap="small"):
            if group:
                unseen = len(before) - SEEN_ROWS
                seen = unseen <= 0 or st.checkbox(f"I have checked all {len(before):,}", key=f"so_{group}_{len(before)}_checked")
                if st.button(f"Sign off {plural(len(before), 'charge')}", key=f"so_{group}_sign", type="primary", disabled=not seen):
                    self._save(before, after, sign=True)
            if dirty and st.button(f"Save {plural(dirty, 'change')} only", key="so_save"):
                self._save(before, after, sign=False)
            if dirty and st.button("Discard changes", key="so_discard", type="tertiary"):
                _forget(before["transaction_id"])
                st.rerun()

    def _save(self, before: pd.DataFrame, after: pd.DataFrame, *, sign: bool) -> None:
        try:
            edits = signoff.edits_from_grid(before, after, raw_record)
            intents = edits + ([signoff.build_signoff(_final(after))] if sign else [])
        except (ValueError, OSError) as e:
            st.error(md_text(f"Could not save: {e}"))
            return
        offers = {o["merchant"]: o for o in signoff.merchant_offers(before, after, raw_record)}
        done = f"Signed off {plural(len(after), 'charge')}" if sign else f"Saved {plural(len(edits), 'change')}"
        if _commit(intents, done, before["transaction_id"].tolist()):
            st.session_state.setdefault(OFFERS_KEY, {}).update(offers)
            st.rerun()

    def _editor(self, rows: pd.DataFrame, before: pd.DataFrame, after: pd.DataFrame, check: bool, group: bool) -> None:
        was = (rows["review_state"] == signoff.CHANGED).any()
        known = group and before["history"].ne("").any()
        columns = [ui.col("date", "Date", 66), ui.col("amount", "Amount", 76, "r", tip="A negative amount is money in."), ui.col("text", "Description", None, min=110),
                   ui.col("category", "Budget line", 122, kind="select", options=self.options, labels=self.labels), ui.col("note", "Note", 62, kind="note", sort=False)]
        columns += [ui.col("was", "Was", 92)] if was else []
        columns += [ui.col("history", "Earlier", 104, tip="Budget lines of this shop's other charges.")] if known else []
        columns += [ui.col("why", "Why", 102, tip=f"What chose the line, or what to look at first.\n{_explanation()}"), ui.col("who", "Person", 58), ui.col("account", "Account", 106)]

        def on_event(event: dict) -> None:
            if event["type"] == "edit":
                draft = {**(st.session_state.get(DRAFT_KEY) or {})}
                draft[event["id"]] = {**draft.get(event["id"], {}), event["col"]: event["value"]}
                st.session_state[DRAFT_KEY] = draft

        ui.table(ROWS_KEY, columns, [{"id": b["transaction_id"], "name": f"{b['description']} {b['date']}", "c": {
            "date": ui.cell(short_day(b["date"], self.newest), s=b["date"]), "amount": ui.cell(money_cents(b["amount"]), bold=True, s=b["amount"]), "text": b["description"] if group else ui.cell(b["text"]),
            "category": a["category"], "note": a["note"], "was": category_name(b["was"]), "history": ui.cell(b["history"], tone="muted"),
            "why": ui.cell(b["flags"] or b["why"], tone="accent" if b["flags"] else "muted", tip=", ".join(filter(None, [b["flags"], b["why"]]))), "who": self.people.get(b["person"], ""), "account": b["account"]}}
            for b, a in zip(before.to_dict("records"), after.to_dict("records"))], check=check, label="Charges to review", rh=28, maxh=620, on_event=on_event)

    def _past(self, rows: pd.DataFrame) -> None:
        ids = set(rows["merchant_id"].dropna()) - {"", "unknown"}
        past = self.df[self.df["merchant_id"].isin(ids) & ~self.df["transaction_id"].isin(self.todo["transaction_id"])]
        past = past.sort_values("date_resolved", ascending=False).head(200)
        _rows_table("so_past", past, self.newest, "No earlier charges")


def _most(values: pd.Series):
    counts = values.dropna().value_counts()
    return counts.index[0] if len(counts) else ""


def _with_draft(before: pd.DataFrame, everything_else: str | None = None) -> pd.DataFrame:
    """The grid with what was changed in it; ``everything_else`` is the line for the charges
    not set one by one."""
    draft, after = st.session_state.get(DRAFT_KEY) or {}, before.copy()
    for column in ("category", "note"):
        base = after[column] if column == "note" or everything_else is None else pd.Series(everything_else, index=after.index)
        after[column] = [draft.get(i, {}).get(column, b) for i, b in zip(after["transaction_id"], base)]
    return after


def _final(after: pd.DataFrame) -> dict[str, str | None]:
    return {t: None if c == signoff.NOT_IN_BUDGET else c for t, c in zip(after["transaction_id"], after["category"])}


def _forget(ids) -> None:
    drop = set(ids)
    st.session_state[DRAFT_KEY] = {i: d for i, d in (st.session_state.get(DRAFT_KEY) or {}).items() if i not in drop}


def _commit(intents: list[dict], done: str, ids: list[str]) -> bool:
    if not intents:
        st.toast("Nothing to save.")
        return False
    try:
        signoff.append(intents)
    except (ValueError, OSError) as e:
        st.toast(md_text(f"Could not save: {e}"))
        return False
    st.session_state[LAST_KEY] = [i["id"] for i in intents]
    st.session_state["_so_turn"] = st.session_state.get("_so_turn", 0) + 1
    st.session_state.pop("_so_ticks_for", None)
    _forget(ids)
    st.toast(md_text(done))
    return True


def _rows_table(key: str, rows: pd.DataFrame, newest: date, empty: str = "None", maxh: int = 320) -> None:
    ui.table(key, [ui.col("date", "Date", 84), ui.col("amount", "Amount", 84, "r"), ui.col("text", "Description", None, min=130), ui.col("line", "Budget line", 140), ui.col("note", "Note", 120)],
             [{"id": str(r["transaction_id"]), "c": {"date": ui.cell(short_day(r["date_resolved"], newest), s=r["date_resolved"]), "amount": ui.cell(money_cents(r["display_amount"]), bold=True, s=float(r["display_amount"])),
                                                     "text": r["merchant"] or r["name"], "line": category_name(signoff.category_label(r["budget_cat"])), "note": r["budget_note"] or ""}}
              for r in rows.to_dict("records")], label="Charges", rh=26, maxh=maxh, empty=empty)


def _shown_rows(ids: list[str]) -> tuple[pd.DataFrame, date]:
    df = st.session_state[page_nav.CUBE_KEY].df
    return df[df["transaction_id"].isin(ids)].sort_values("date_resolved", ascending=False), date.fromisoformat(df["date_resolved"].dropna().max()[:10])


@dialog("The rule also moves earlier charges")
def confirm_rule(merchant: str, category: str, moves: list[str], intents: list[dict], only: list[dict], done: str, ids: list[str]) -> None:
    rows, newest = _shown_rows(moves)
    ui.note(f"{merchant} to {category_name(category)}: {plural(len(moves), 'charge')} outside this list, {usd(net_amount(rows)) if len(rows) else '$0'}. Charges you set by hand keep their line.")
    _rows_table("so_moves", rows, newest)
    with st.container(horizontal=True, gap="small"):
        if st.button("Move them too", key="so_confirm_all", type="primary") and _commit(intents, done, ids):
            close()
            st.rerun()
        if st.button("Only the ticked charges, no rule", key="so_confirm_only") and _commit(only, done, ids):
            close()
            st.rerun()


# -- rules, offers and what was signed off ---------------------------------------------
def _offers(df: pd.DataFrame, current: list[dict], categories: dict) -> None:
    """After a fix, offer the shop-wide rule it suggests, with the charges it would move."""
    offers = st.session_state.get(OFFERS_KEY) or {}
    ready = {}
    for merchant, offer in list(offers.items()):
        record = raw_record(offer["transaction_id"])
        if record is None:
            del offers[merchant]
            continue
        rules = signoff.merchant_rules(record, all_raw_records(), offer["category"])
        ready[merchant] = (offer, rules, signoff.rule_preview(rules, current, all_raw_records(), categories))
    if not ready:
        return
    with ui.panel("so_offers_box", "Make it the default", "for every charge from the shop, past and future"):
        event = ui.table("so_offers_table", [ui.col("name", "Shop", None, min=140), ui.col("line", "Budget line", 160), ui.col("moves", "Also moves", 110, "r"), ui.col("x", "", 190, "r", kind="acts", sort=False)],
                         [{"id": m, "name": m, "c": {"name": m, "line": category_name(o["category"]), "moves": plural(len(moves), "charge"),
                                                     "x": [{"id": "see", "v": "Show", "off": not moves}, {"id": "yes", "v": "Make rule"}, {"id": "no", "v": "No"}]}} for m, (o, _, moves) in ready.items()],
                         label="Rules offered", rh=34)
    if event and event["type"] == "act":
        offer, rules, moves = ready[event["id"]]
        if event["act"] == "see":
            show_moves(f"{event['id']} to {category_name(offer['category'])}", moves)
        elif event["act"] == "yes":
            _write(rules, f"{offer['merchant']} now goes to {category_name(offer['category'])}.", saved=lambda: offers.pop(event["id"]))
        else:
            del offers[event["id"]]
            st.rerun()


@dialog("Charges a rule would move")
def show_moves(what: str, ids: list[str]) -> None:
    rows, newest = _shown_rows(ids)
    ui.note(f"{what}. Charges you set by hand keep their line.")
    _rows_table("so_moves", rows, newest)


def _write(intents: list[dict], done: str, *, revoke: str | None = None, saved=None) -> None:
    def write() -> None:
        signoff.append(intents)
        if revoke:
            manual_edits.revoke(revoke, note="replaced from Review")

    save_and_rerun(write, done, after=saved)


def _rule_label(rule: dict) -> str:
    match = rule.get("match") or {}
    if rule.get("scope") == "description":
        return f"description has {match.get('description_contains', '')}"
    return match.get("merchant_name_normalized") or match.get("merchant_entity_id", "")


def _batch_rules(todo: pd.DataFrame, edits_by_id: dict, options: list[str]) -> None:
    """The rules that chose these charges' lines. The ones written here can be pointed at
    another line or deleted; the others are overridden with a rule for the shop."""
    if todo.empty:
        return
    mine = todo.loc[todo["budget_source"] == "edit", "budget_edit_id"].map(edits_by_id.get).dropna()
    mine = Counter(r["id"] for r in mine if r.get("scope") in ("merchant", "description"))
    pinned = todo.loc[todo["budget_source"].str.startswith("pinned:"), "budget_source"].value_counts()
    transformer = todo.loc[(todo["budget_source"] == "fold") & (todo["category_update_step"] == "mechanical"), "category_update_reason"].value_counts()
    options = [*options, signoff.NOT_IN_BUDGET]
    rows = [{"id": i, "name": _rule_label(edits_by_id[i]), "c": {"rule": _rule_label(edits_by_id[i]), "kind": "yours", "n": f"{n:,}", "line": signoff.rule_category(edits_by_id[i]),
                                                                  "x": [{"id": "delete", "v": "Delete", "t": "bad"}]}} for i, n in mine.items()]
    others = [{"id": f"pinned:{s}", "c": {"rule": s.removeprefix("pinned:"), "kind": ui.cell("pinned", tip="Lives in budget.yaml and in the converter's PINNED_RULES; change both. A rule made here overrides it."), "n": f"{n:,}"}} for s, n in pinned.items()]
    others += [{"id": f"rule:{r}", "c": {"rule": str(r), "kind": ui.cell("category rule", tip="Listed on Rules. A rule made here overrides it for the budget."), "n": f"{n:,}"}} for r, n in transformer.items()]
    if not rows and not others:
        return
    with ui.panel("so_rules", "Rules behind these charges", plural(len(rows) + len(others), "rule")):
        if rows:
            event = ui.table("so_own_rules", [ui.col("rule", "Your rule", None, min=140), ui.col("line", "Budget line", 160, kind="select", options=options, labels={c: category_name(c) for c in options}),
                                              ui.col("n", "Charges", 70, "r"), ui.col("x", "", 66, "r", kind="acts", sort=False)], rows, label="Your rules", rh=32)
            if event and event["type"] == "edit":
                change_rule(event["id"], event["value"])
            elif event and event["type"] == "act":
                save_and_rerun(lambda: manual_edits.revoke(event["id"], note="deleted from Review"), "Rule deleted. Its charges fall back to the budget model.")
        if others:
            ui.table("so_other_rules", [ui.col("rule", "Rule", None, min=140), ui.col("kind", "Kind", 120), ui.col("n", "Charges", 70, "r")], others, label="Other rules", rh=27, maxh=240)


@dialog("Change rule")
def change_rule(rule_id: str, choice: str) -> None:
    entries = signoff.load_entries()
    rule = next((e for e in entries if e.get("id") == rule_id), None)
    if rule is None:
        ui.note("This rule is gone.", "bad")
        return
    df = st.session_state[page_nav.CUBE_KEY].df
    changed = signoff.retarget(rule, choice)
    moves = signoff.rule_preview([changed], budget_edits.resolve(entries), all_raw_records(), dict(zip(df["transaction_id"], df["budget_cat"])), retire=rule_id)
    ui.lines([("Rule", _rule_label(rule)), ("From", category_name(signoff.rule_category(rule))), ("To", category_name(choice)), ("Moves", plural(len(moves), "charge"))])
    rows, newest = _shown_rows(moves)
    if len(rows):
        _rows_table("so_moves", rows, newest, maxh=240)
    if st.button("Change rule", key="so_rule_change", type="primary"):
        _write([changed], f"The rule now sets {category_name(choice)}.", revoke=rule_id)


def _suggestions(df: pd.DataFrame, current: list[dict], categories: dict) -> None:
    found = signoff.rule_suggestions(current, raw_record, dict(zip(df["transaction_id"], df["merchant"].fillna(""))))
    ready = {}
    for s in found:
        record = raw_record(s["transaction_id"])
        if record is not None:
            rules = signoff.merchant_rules(record, all_raw_records(), s["category"])
            ready[s["transaction_id"]] = (s, rules, signoff.rule_preview(rules, current, all_raw_records(), categories))
    if not ready:
        return
    with ui.panel("so_make", "Rules you could make", "moved by hand more than once, always to one line"):
        event = ui.table("so_suggest", [ui.col("name", "Shop", None, min=130), ui.col("line", "Budget line", 140), ui.col("edits", "By hand", 66, "r"), ui.col("moves", "Also moves", 86, "r"), ui.col("x", "", 134, "r", kind="acts", sort=False)],
                         [{"id": i, "name": s["merchant"], "c": {"name": s["merchant"], "line": category_name(s["category"]), "edits": f"{s['edits']:,}", "moves": f"{len(moves):,}",
                                                                 "x": [{"id": "see", "v": "Show", "off": not moves}, {"id": "make", "v": "Make rule"}]}} for i, (s, _, moves) in ready.items()], label="Rules you could make", rh=32, maxh=260)
    if event and event["type"] == "act":
        s, rules, moves = ready[event["id"]]
        if event["act"] == "see":
            show_moves(f"{s['merchant']} to {category_name(s['category'])}", moves)
        else:
            _write(rules, f"{s['merchant']} now goes to {category_name(s['category'])}.")


def _recent(entries: list[dict], limit: int = 8) -> None:
    recent = _recent_signoffs(entries)[:limit]
    if not recent:
        return
    with ui.panel("so_recent", "Recent sign-offs"):
        event = ui.table("so_recent_table", [ui.col("when", "When", 134), ui.col("n", "Charges", 66, "r"), ui.col("note", "Note", None, min=90), ui.col("x", "", 60, "r", kind="acts", sort=False)],
                         [{"id": e["id"], "name": e.get("created_at", ""), "c": {"when": str(e.get("created_at", ""))[:16].replace("T", " "), "n": f"{len((e.get('set') or {}).get('reviewed') or {}):,}",
                                                                                 "note": e.get("note") or "", "x": [{"id": "undo", "v": "Undo"}]}} for e in recent], label="Recent sign-offs", rh=30)
    if event and event["type"] == "act":
        save_and_rerun(functools.partial(manual_edits.revoke, event["id"], note="sign-off undone"), "Sign-off undone. Its charges are back in review.")
