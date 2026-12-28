"""Helpers for the AppTest UI suite: boot the real app, find widgets, read text.

The suite drives the actual `app.py` headless via `streamlit.testing.v1.AppTest`
(no browser, no server) against the real read-only archive. Write paths are
redirected by the autouse fixtures in conftest.py — see there before adding any
test that presses a save/revoke/delete button.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[2]
APP = str(ROOT / "app.py")


VIEWS = ["Month", "Spending", "Budget", "Merchants", "Cash flow",
         "Review", "Suggestions", "Conflicts",
         "Overrides", "Rules", "Checks", "Settings"]
_URLS = {"Month": "", "Conflicts": "data-issues"}


def go(at: AppTest, view: str) -> AppTest:
    """Switch to a view (only the active one renders) and fail on any exception."""
    # A real sidebar click cannot be simulated; this is the state one leaves behind.
    url = _URLS.get(view, view.lower().replace(" ", "-"))
    at._page_hash = next(page_hash for page_hash, info in at._registered_pages.items()
                         if info.get("url_pathname") == url)
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def require_archive() -> None:
    from config_io import load_app_config

    archives = load_app_config().resolved_archive_paths
    if not all(Path(p).exists() for p in archives):
        pytest.skip("real transaction archive not present")


def boot(view: str = "Spending") -> AppTest:
    """Run app.py against the real archive and open `view`; fail on any uncaught
    exception."""
    require_archive()
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return go(at, view)


def widget(seq, *, key: str | None = None, key_prefix: str | None = None,
           label: str | None = None):
    """First widget in an AppTest accessor matching key / key prefix / label."""
    for w in seq:
        if key is not None and w.key == key:
            return w
        if key_prefix is not None and (w.key or "").startswith(key_prefix):
            return w
        if label is not None and getattr(w, "label", None) == label:
            return w
    have = [(w.key, getattr(w, "label", None)) for w in seq]
    raise AssertionError(
        f"no widget with key={key!r} key_prefix={key_prefix!r} label={label!r}; "
        f"present: {have}")


def _components(at: AppTest) -> dict:
    return {el.key: el for el in at.get("bidi_component")}


def shown(at: AppTest, key: str) -> dict | None:
    """What one of the app's own components was given to draw, or None when it is absent."""
    el = _components(at).get(key)
    return None if el is None else json.loads(el.proto.json)


def data(at: AppTest, key: str) -> dict:
    found = shown(at, key)
    assert found is not None, f"no component {key!r}; present: {sorted(_components(at))}"
    return found


def send(at: AppTest, key: str, **event) -> AppTest:
    """Do what a press inside a component does: hand the app its event and rerun."""
    states = at._tree.get_widget_states()
    state = states.widgets.add()
    state.id = f"$$STREAMLIT_INTERNAL_KEY_{_components(at)[key].proto.id}__events"
    state.json_trigger_value = json.dumps([{"event": "event", "value": event}])
    at._run(states)
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def press(at: AppTest, key: str) -> AppTest:
    """Press a native button and fail on any exception."""
    widget(at.button, key=key).click()
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def rows(at: AppTest, key: str) -> dict[str, dict]:
    """A table's rows by id, each as ``{column: cell}``."""
    return {row["id"]: row["c"] for row in data(at, key)["rows"]}


def value(cell) -> str:
    """The text of a cell, as the reader sees it."""
    return str(cell.get("v", "")) if isinstance(cell, dict) else str(cell or "")


def amount(cell) -> float:
    """The exact figure behind a cell that shows it rounded."""
    return float(cell["s"])


def figure(at: AppTest, key: str, label: str) -> str:
    """One total of a page's figure strip."""
    items = {f["label"]: f["value"] for f in data(at, key)["figures"]}
    assert label in items, f"no figure {label!r}; present: {list(items)}"
    return items[label]


def money_to_f(s: str) -> float:
    return float(str(s).replace("$", "").replace(",", "").replace("\u2212", "-"))


def open_first_merchant(at: AppTest) -> str:
    """Open a merchant and its Fix form; returns the merchant's id."""
    go(at, "Merchants")
    merchant = data(at, "merchant_pick")["picked"]
    press(at, "fix_merchant")
    return merchant


def texts(at: AppTest) -> list[str]:
    """All text the page shows outside its components."""
    out: list[str] = []
    for accessor in ("markdown", "caption", "info", "success", "warning", "error", "title", "header", "subheader"):
        out += [str(el.value) for el in getattr(at, accessor, [])]
    return out + [str(el.proto.body) for el in at.get("html")]


def says(at: AppTest, text: str) -> bool:
    return any(text in t for t in texts(at))
