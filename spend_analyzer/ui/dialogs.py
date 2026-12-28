"""Dialogs that stay open while the page behind them redraws. What is open is session state,
so a page only asks for one and the shell shows it last, after the page itself."""
from __future__ import annotations

import functools
from collections.abc import Callable

import streamlit as st

_OPEN = "_dialog_open"
_BODIES: dict[str, tuple[Callable, str, str]] = {}


def dialog(title: str, *, width: str = "medium") -> Callable[[Callable], Callable]:
    """Mark a function as a dialog's body. Calling it opens the dialog; its arguments are
    kept until it closes, so pass ids and plain values."""
    def register(body: Callable) -> Callable:
        name = f"{body.__module__}.{body.__qualname__}"
        _BODIES[name] = (body, title, width)

        @functools.wraps(body)
        def open_it(*args, **kwargs) -> None:
            st.session_state[_OPEN] = (name, args, kwargs)

        return open_it
    return register


def close() -> None:
    st.session_state.pop(_OPEN, None)


def show_open() -> None:
    held = st.session_state.get(_OPEN)
    if held is None:
        return
    name, args, kwargs = held
    body, title, width = _BODIES[name]
    st.dialog(title, width=width, on_dismiss=close)(body)(*args, **kwargs)
