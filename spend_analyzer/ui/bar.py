"""The bar across the top of every page, and the filters it holds.

A filter keeps its value while the viewer moves between pages; a page shows the ones that
change what it draws and ignores the rest.
"""
from __future__ import annotations

import html
from collections.abc import Callable, Iterable
from datetime import date

import streamlit as st

import settings
from cube import Cube, GroupingSpec
from periods import CUSTOM, PRESETS, add_months, month_end, month_start, preset_range
from viz import first_names, md_text

MONTH_KEY = "f_month"
PERIOD_KEY = "f_period"
FLOWS = {"spend": "Spending", "income": "Income", "All": "All"}
EVERYONE = "Both"
ACCOUNT_WORDS = {"depository": "Bank", "credit": "Credit"}


def resolve_period(preset: str, picked, anchor: date, earliest: date) -> tuple[date, date, bool]:
    """The dates a period covers, inside the archive, and whether it holds any."""
    date_from, date_to = preset_range(preset, anchor, earliest)
    # A date range is a single date while its second end is still being picked.
    if preset == CUSTOM and isinstance(picked, (list, tuple)) and len(picked) == 2:
        date_from, date_to = picked
    if date_to < earliest:
        return date_to, date_to, False
    return max(date_from, earliest), min(date_to, anchor), True


def day(d: date, *, year: bool = False) -> str:
    return f"{d:%-d %b %Y}" if year else f"{d:%-d %b}"


def span(first: date, last: date, newest: date) -> str:
    """`Sep 2025 to 10 Jun`: whole months by name, other ends by day, and the year only
    where it is not the newest one."""
    whole_end = last == month_end(last)
    if first == month_start(last) and whole_end:
        return f"{first:%B %Y}"
    start = (f"{first:%b}" if first.day == 1 else day(first)) + (f" {first:%Y}" if first.year != last.year else "")
    end = (f"{last:%b}" if whole_end else day(last)) + (f" {last:%Y}" if last.year != newest.year else "")
    return f"{start} to {end}"


class Bar:
    """Controls are added in the order a page calls them; ``spec`` collects what they mean."""

    def __init__(self, cube: Cube, earliest: date, anchor: date) -> None:
        self.cube, self.earliest, self.archive_end = cube, earliest, anchor
        self.anchor = anchor
        self.filters: dict = {}
        self.month = month_start(anchor)
        self.box = st.container(key="topbar", horizontal=True, vertical_alignment="center", gap="small")

    # -- time ---------------------------------------------------------------
    def month_stepper(self) -> date:
        """The month the page is about; the period then ends with it."""
        first, last = month_start(self.earliest), month_start(self.archive_end)
        held = st.session_state.get(MONTH_KEY) or last
        self.month = min(max(held, first), last)
        self.anchor = min(self.archive_end, month_end(self.month))
        name = f"{self.month:%B %Y}" + (f", day {self.anchor.day}" if self.anchor < month_end(self.month) else "")

        def step(n: int) -> None:
            st.session_state[MONTH_KEY] = add_months(self.month, n)

        with self.box.container(key="stepper", horizontal=True, vertical_alignment="center", gap="small", width="content"):
            st.button("Earlier month", key="month_back", on_click=step, args=(-1,), disabled=self.month <= first)
            st.html(f'<h1 class="title">{html.escape(name)}</h1>', width="content")
            st.button("Later month", key="month_on", on_click=step, args=(1,), disabled=self.month >= last)
        return self.month

    def title(self, text: str) -> None:
        self.box.html(f'<h1 class="title">{html.escape(text)}</h1>', width="content")

    def period(self) -> tuple[date, date]:
        preset, picked = self._held_period()
        date_from, date_to, any_data = resolve_period(preset, picked, self.anchor, self.earliest)
        name = span(date_from, date_to, self.archive_end) if any_data else preset
        with self.drop("period", "Period", name):
            st.radio("Period", PRESETS, key=PERIOD_KEY, index=PRESETS.index(preset), persist_state="session",
                     on_change=self.close, args=("period",), kwargs={"unless": CUSTOM})
            if preset == CUSTOM:
                st.date_input("Date range", value=(self.earliest, self.archive_end), min_value=self.earliest,
                              max_value=self.archive_end, key="f_range", persist_state="session")
            st.caption(f"{day(date_from, year=True)} to {day(date_to, year=True)}" if any_data
                       else f"The archive starts {day(self.earliest, year=True)}.")
        self._dates = (date_from, date_to)
        return self._dates

    @property
    def preset(self) -> str:
        return self._held_period()[0]

    def _held_period(self):
        preset = st.session_state.get(PERIOD_KEY) or settings.get("period")
        return (preset if preset in PRESETS else PRESETS[0]), st.session_state.get("f_range")

    # -- who and what -------------------------------------------------------
    def person(self) -> None:
        people = self.cube.distinct("person")
        names = first_names(people)
        if len(people) == 2:
            chosen = self.box.segmented_control("Person", [EVERYONE, *people], default=EVERYONE, required=True, format_func=lambda p: names.get(p, p),
                                                key="f_person", label_visibility="collapsed", persist_state="session")
            if chosen in people:
                self.filters["person"] = [chosen]
        elif len(people) > 2:
            self.several("Person", "person", people)

    def flow(self) -> str:
        held = st.session_state.get("f_flow") or "spend"
        with self.drop("flow", "Flow", FLOWS[held]):
            flow = st.radio("Flow", list(FLOWS), format_func=FLOWS.get, key="f_flow", persist_state="session",
                            on_change=self.close, args=("flow",))
        if flow != "All":
            self.filters["flow"] = flow
        return flow

    def facets(self) -> None:
        self.several("Account", "account_type", self.cube.distinct("account_type"), ACCOUNT_WORDS)
        self.several("Channel", "channel", self.cube.distinct("channel"))
        self.several("Necessity", "necessity", self.cube.distinct("necessity"))

    def several(self, label: str, column: str, options: Iterable[str], words: dict | None = None) -> list[str]:
        """A dropdown of ticks; none ticked means all of them."""
        options, words = list(options), words or {}
        keys = {o: f"f_{column}_{o}" for o in options}

        def name(option: str) -> str:
            return words.get(option, str(option).capitalize())

        chosen = [o for o in options if st.session_state.get(keys[o])]
        shown = ("All" if not chosen else ", ".join(map(name, chosen)) if len(chosen) <= 2 else f"{len(chosen)} of {len(options)}")

        def clear() -> None:
            for key in keys.values():
                st.session_state[key] = False

        with self.drop(column, label, shown):
            for option in options:
                st.checkbox(md_text(name(option)), key=keys[option], persist_state="session")
            st.button("All", key=f"f_{column}_clear", on_click=clear, disabled=not chosen)
        if chosen:
            self.filters[column] = chosen
        return chosen

    def one(self, label: str, key: str, options: dict, default, *, tip: str = "") -> object:
        """A dropdown holding one choice, kept while the session lasts. ``default`` may be
        a choice this page cannot offer just now."""
        held = next((c for c in (st.session_state.get(key, default), default) if c in options), next(iter(options)))
        with self.drop(key, label, options[held]):
            return st.radio(label, list(options), index=list(options).index(held), format_func=options.get, key=key,
                            persist_state="session", on_change=self.close, args=(key,), help=tip or None)

    def find(self, key: str, *, submit: Callable[[str], None] | None = None) -> str:
        """``submit`` is for a page with nothing to narrow: it carries the text elsewhere."""
        with self.box.container(key=f"find_{key}"):
            text = st.text_input("Find", key=key, placeholder="Find", label_visibility="collapsed",
                                 persist_state=None if submit else "session")
        if text and submit:
            submit(text)
        return text or ""

    def gap(self) -> None:
        """What follows sits at the right end."""
        self.box.container(key="bargap", width="stretch").empty()

    # -- plumbing -----------------------------------------------------------
    def drop(self, key: str, label: str, value: str):
        # A new key closes the list, which Streamlit otherwise leaves open after a choice.
        return self.box.popover(f"{label} **{md_text(value)}**", key=f"drop_{key}_{st.session_state.get(f'_drop_{key}', 0)}")

    def close(self, key: str, *, unless: str | None = None) -> None:
        if unless is None or st.session_state.get(PERIOD_KEY) != unless:
            st.session_state[f"_drop_{key}"] = st.session_state.get(f"_drop_{key}", 0) + 1

    def spec(self, *, flow: str | None = None) -> GroupingSpec:
        """What the controls add up to. A page without a period control is about the default one."""
        if not hasattr(self, "_dates"):
            preset, picked = self._held_period()
            first, last, _ = resolve_period(preset, picked, self.anchor, self.earliest)
            self._dates = (first, last)
        filters = {**self.filters, **({"flow": flow} if flow else {})}
        return GroupingSpec(filters=filters, date_from=str(self._dates[0]), date_to=str(self._dates[1]))
