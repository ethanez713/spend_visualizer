"""The design tokens: one name per role, one value per theme.

Views, components and charts name a token as a CSS custom property (``var(--accent)``);
nothing outside this file writes a colour or asks which theme is active.
``.streamlit/config.toml`` repeats the few values Streamlit's own widgets need.
"""
from __future__ import annotations

from pathlib import Path

import streamlit as st

from ui import icons

FONT_HEADING = '"Piazzolla", Georgia, "Times New Roman", serif'
FONT_BODY = '"Geist", "Segoe UI", "Helvetica Neue", Arial, sans-serif'

LIGHT = {
    "page": "#FFFFFF", "raised": "#FFFFFF", "ground": "#F3F4F6", "track": "#ECEDF1", "border": "#E3E4E8",
    "ink": "#17181C", "ink-2": "#43464F", "muted": "#5F636E", "faint": "#6E727D", "mark": "#C4C7CF",
    "accent": "#2540C4", "accent-wash": "#E4E8FB", "on-accent": "#FFFFFF", "accent-rgb": "37 64 196",
    "good": "#1D6E48", "bad": "#B8371B", "over-wash": "#FBE6E0",
    "picked": "#17181C", "on-picked": "#FFFFFF", "shadow": "0 6px 24px rgb(23 24 28 / .14)",
}
DARK = {
    "page": "#101116", "raised": "#17181F", "ground": "#1C1E25", "track": "#24262E", "border": "#292B33",
    "ink": "#F0F1F4", "ink-2": "#C5C8D0", "muted": "#A3A7B2", "faint": "#8B909C", "mark": "#4B4F5B",
    "accent": "#8EA2FF", "accent-wash": "#232A4D", "on-accent": "#101116", "accent-rgb": "142 162 255",
    "good": "#58C893", "bad": "#FF8A6B", "over-wash": "#43211A",
    "picked": "#F0F1F4", "on-picked": "#17181C", "shadow": "0 6px 24px rgb(0 0 0 / .5)",
}
# Categorical fills in order; what comes after the last joins "everything else". The same in
# both themes, with the label ink each one carries.
SERIES = [("#2540C4", "#FFFFFF"), ("#5F78E8", "#101116"), ("#9FB0F5", "#101116"),
          ("#E08A5B", "#101116"), ("#B8371B", "#FFFFFF"), ("#7C808B", "#101116")]

_CSS = Path(__file__).parent / "ui" / "page.css"


def is_dark() -> bool:
    try:
        return st.context.theme.type == "dark"
    except Exception:  # noqa: BLE001 — no script run (imports, unit tests) ⇒ light
        return False


def _root_vars(tokens: dict[str, str]) -> str:
    named = {**tokens, "font-heading": FONT_HEADING, "font-body": FONT_BODY}
    for i, (fill, label) in enumerate(SERIES, 1):
        named |= {f"s{i}": fill, f"on-s{i}": label}
    return ":root{" + "".join(f"--{name}:{value};" for name, value in named.items()) + "}"


def apply() -> None:
    st.html(f"<style>{_root_vars(DARK if is_dark() else LIGHT)}{_CSS.read_text(encoding='utf-8')}{icons.css()}</style>")


def series_token(index: int) -> str:
    """The token of the n-th category in a chart, counted from 0."""
    return f"s{min(index, len(SERIES) - 1) + 1}"


def _luminance(color: str) -> float:
    def channel(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two ``#RRGGBB`` colours."""
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)
