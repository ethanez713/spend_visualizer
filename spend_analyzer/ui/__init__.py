"""The app's own components: one table, one chart, one figure strip, and the panel that
frames them. Each is a local Streamlit component; what a click or an edit does is decided
in Python from the event it sends.

Data reaches the page as text nodes, never as markup, so a payee's name cannot become HTML.
"""
from __future__ import annotations

import html
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import streamlit as st

_HERE = Path(__file__).parent


def _component(name: str):
    script = "\n".join((_HERE / f).read_text(encoding="utf-8") for f in ("common.js", f"{name}.js"))
    return st.components.v2.component(f"household_{name}", js=script,
                                      css=(_HERE / "component.css").read_text(encoding="utf-8"))


_MOUNTS = {name: _component(name) for name in ("grid", "chart", "figures", "keys", "browser")}


def _mount(name: str, key: str, data: dict, on_event: Callable[[dict], None] | None = None) -> dict | None:
    """Show a component. ``on_event`` runs before the page does, for an event that changes
    what is drawn above the component; the event is also returned, once."""
    def handle() -> None:
        event = (st.session_state.get(key) or {}).get("event")
        if event and on_event:
            on_event(event)

    result = _MOUNTS[name](key=key, data=data, on_event_change=handle)
    return result.get("event")


def col(k: str, t: str = "", w: int | None = None, a: str = "l", kind: str = "", **more) -> dict:
    """A table column: ``w`` in pixels (none shares what is left), ``a`` is ``l`` or ``r``.
    ``kind`` picks how its cells are drawn (see ``DRAW`` in ``grid.js``)."""
    return {"k": k, "t": t, "w": w, "a": a, "kind": kind, **more}


def table(key: str, columns: list[dict], rows: list[dict], *, label: str, total: dict | None = None,
          pick: bool = False, picked: str | None = None, check: bool = False, rh: int = 29,
          maxh: int | None = None, follow: bool = False, more: str = "", sort: dict | None = None, empty: str = "None",
          on_event: Callable[[dict], None] | None = None) -> dict | None:
    """Rows are ``{"id", "c": {column: cell}, "name", "dim"}``. Events: ``pick`` (id),
    ``check`` (kept here, see ``checked``), ``act`` (id, act), ``cell`` (id, col), ``edit``
    (id, col, value), ``sort`` (k, down), ``more``. ``follow`` leaves the arrows and Enter
    to a keypad on the same page."""
    def handle(event: dict) -> None:
        if event["type"] == "check":
            shown = {row["id"] for row in rows}
            kept = [i for i in checked(key) if i not in shown]
            st.session_state[_ticks_key(key)] = {"ids": kept + event["ids"], "seq": event["seq"]}
        if on_event:
            on_event(event)

    ticks = st.session_state.get(_ticks_key(key)) or {"ids": [], "seq": 0}
    data: dict[str, Any] = {
        "columns": columns, "rows": rows, "total": total, "pick": pick, "picked": picked, "check": check,
        "rh": rh, "maxh": maxh and _whole_rows(maxh, rh), "follow": follow, "more": more, "empty": empty, "label": label}
    if sort is not None:
        data["sort"] = sort
    if check:
        data |= {"checked": checked(key, rows), "seq": ticks["seq"]}
    return _mount("grid", key, data, handle)


def _whole_rows(maxh: int, rh: int) -> int:
    """The height nearest ``maxh`` that ends at the bottom of a row, under a header of 27."""
    return 27 + round((maxh - 27) / rh) * rh


def _ticks_key(key: str) -> str:
    return f"_ticks_{key}"


def checked(key: str, rows: list[dict] | None = None) -> list[str]:
    """The ids ticked in a table, limited to ``rows`` when given."""
    ids = (st.session_state.get(_ticks_key(key)) or {}).get("ids", [])
    shown = None if rows is None else {row["id"] for row in rows}
    return [i for i in ids if shown is None or i in shown]


def set_checked(key: str, ids: list[str]) -> None:
    held = st.session_state.get(_ticks_key(key)) or {"seq": 0}
    st.session_state[_ticks_key(key)] = {"ids": ids, "seq": held["seq"] + 1}


def chart(key: str, kind: str, *, label: str, height: int, **data) -> dict | None:
    return _mount("chart", key, {"kind": kind, "label": label, "height": height, **data})


def keypad(key: str, on_event: Callable[[dict], None], **data) -> None:
    """The card that settles one shop, by mouse or by keyboard (see ``keys.js``)."""
    _mount("keys", key, data, on_event)


def close_drawer_after_choice() -> None:
    _mount("browser", "drawer", {"drawer": True})


def theme_picker(paths: list[str]) -> None:
    _mount("browser", "theme_choice", {"paths": paths})


def copy_button(key: str, name: str, text: str) -> None:
    _mount("browser", key, {"name": name, "copy": text})


def progress(done: int, total: int, label: str) -> None:
    share = done / total * 100 if total else 100
    st.html(f'<div class="progress" role="progressbar" aria-label="{html.escape(label)}" aria-valuenow="{done}" '
            f'aria-valuemin="0" aria-valuemax="{total}"><i style="width:{max(share, 1):.1f}%"></i></div>')


def figures(key: str, items: Sequence[dict | None], *, label: str = "Totals") -> str | None:
    """The strip of totals: ``figure(...)`` entries. Returns the ``act`` of one pressed."""
    event = _mount("figures", key, {"figures": [i for i in items if i], "label": label})
    return event["id"] if event else None


def figure(label: str, value: str, note: str = "", tone: str = "", *, act: str = "", tip: str = "") -> dict:
    return {"label": label, "value": value, "note": note, "t": tone, "act": act, "tip": tip}


def cell(v, *, tone: str = "", bold: bool = False, s=None, tip: str = "", **more) -> dict:
    # A numpy value does not go through JSON, which is how a component gets its data.
    out: dict[str, Any] = {"v": v, **{k: x.item() if hasattr(x, "item") else x for k, x in more.items()}}
    if tone:
        out["t"] = tone
    if bold:
        out["b"] = True
    if s is not None:
        out["s"] = s
    if tip:
        out["tip"] = tip
    return out


class Panel:
    def __init__(self, tools, body):
        self.tools, self._body = tools, body


def legend(items: list[tuple[str, str, str]]) -> str:
    """Header key: ``(shape, token, text)`` with shape ``box``, ``bar``, ``ring`` or ``line``."""
    return "".join(f'<span class="key"><i class="{shape}" style="--k:var(--{token})"></i>{html.escape(text)}</span>'
                   for shape, token, text in items)


@contextmanager
def panel(key: str, title: str, note: str = "", *, keys: str = "", stretch: bool = False) -> Iterator[Panel]:
    """A framed section. ``panel.tools`` is the header's right side, for native controls."""
    with st.container(key=f"panel_{key}", gap=None, height="stretch" if stretch else "content") as body:
        with st.container(key=f"phead_{key}", horizontal=True, vertical_alignment="center", gap="small"):
            st.html(f'<h2 class="ptitle">{html.escape(title)}</h2>', width="content")
            tools = st.container(key=f"ptools_{key}", horizontal=True, horizontal_alignment="right",
                                 vertical_alignment="center", gap="small")
            if note or keys:
                tools.html(f'<div class="pnote">{keys}<span>{html.escape(note)}</span></div>', width="content")
        yield Panel(tools, body)


def note(text: str, tone: str = "") -> None:
    """A plain line inside a panel, in words."""
    st.html(f'<p class="says {tone}">{html.escape(text)}</p>')


def lines(items: list[tuple[str, str]]) -> None:
    """Facts as rows of a label and its value."""
    st.html('<dl class="facts">' + "".join(
        f"<dt>{html.escape(name)}</dt><dd>{html.escape(value)}</dd>" for name, value in items) + "</dl>")


def attention(title: str, text: str = "", *, tone: str = "") -> None:
    """A state that takes the place of content: nothing found, unavailable, failed."""
    body = f"<p>{html.escape(text)}</p>" if text else ""
    st.html(f'<div class="attention {tone}" role="{"alert" if tone == "bad" else "status"}">'
            f"<h2>{html.escape(title)}</h2>{body}</div>")
