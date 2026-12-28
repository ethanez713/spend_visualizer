"""Shared presentation helpers: formatting and safe export."""
from __future__ import annotations

import functools
import hashlib
from datetime import date

import pandas as pd

import settings


def money(x: float) -> str:
    """Whole dollars for a total; cents only under $10, where rounding would hide the
    amount. A single transaction's amount uses `money_cents`."""
    try:
        if x != x:
            return "—"
        sign = "−" if x < 0 else ""
        return f"{sign}${abs(x):,.0f}" if abs(x) >= 10 else f"{sign}${abs(x):,.2f}"
    except (TypeError, ValueError):
        return "—"


def plural(n: int, noun: str) -> str:
    """`1 row`, `2 rows`."""
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def money_cents(x: float) -> str:
    return f"{'−' if x < 0 else ''}${abs(x):,.2f}"


def num(x) -> str:
    """A total without its sign of currency, for a table column: whole dollars unless the
    household asked for cents."""
    if x is None or x != x:
        return "\u2013"
    places = 2 if settings.get("cents") else 0
    text = f"{abs(x):,.{places}f}"
    return f"\u2212{text}" if x < 0 and float(text.replace(",", "")) else text


def usd(x) -> str:
    text = num(x)
    return text if text == "\u2013" else f"\u2212${text[1:]}" if text.startswith("\u2212") else f"${text}"


def signed(x: float, unit: str = "") -> str:
    text = num(abs(x))
    return text if not float(text.replace(",", "")) else f"{'\u2212' if x < 0 else '+'}{unit}{text}"


def pct(x) -> str:
    return "\u2013" if x is None or x != x else f"{x:,.0f}%".replace("-", "\u2212")


def short_day(iso, newest: date) -> str:
    """`8 Mar`, with the year once it could be mistaken for the current one's."""
    if not isinstance(iso, str) or not iso:
        return "\u2013"
    d = date.fromisoformat(iso[:10])
    return f"{d:%-d %b}" if abs((newest - d).days) < 330 else f"{d:%-d %b %Y}"


def first_names(people) -> dict[str, str]:
    """What to call each person in a narrow place: the first name, unless two share one."""
    first = {str(p): str(p).split(" ")[0] for p in people}
    shared = [n for n in first.values() if list(first.values()).count(n) > 1]
    return {p: p if n in shared else n for p, n in first.items()}


@functools.cache
def _taxonomy_names() -> frozenset[str]:
    from taxonomy import load_taxonomy
    return frozenset(str(spec[t]) for spec in load_taxonomy().atoms.values() for t in ("tier1", "tier2") if spec.get(t))


def category_name(name) -> str:
    """The built-in categories in sentence case; one the household named is left as written."""
    text = str(name)
    if text not in _taxonomy_names():
        return text
    first, *rest = text.split(" ")
    return " ".join([first, *(w.lower() if w[1:].islower() else w for w in rest)])


def net_amount(rows: pd.DataFrame) -> float:
    """What a list of transactions adds up to: money out less money in, or the money in
    when the list holds nothing but income."""
    out = float(rows["amount"].sum())
    return -out if (rows["flow"] == "income").all() else out


def money_md(x: float) -> str:
    """`money` for Markdown surfaces (captions, st.markdown): two bare dollar signs
    in one string are read as LaTeX delimiters and garble the text between them."""
    return money(x).replace("$", "\\$")


_MD_SPECIAL = str.maketrans({c: "\\" + c for c in "\\`*_[]$~"})


def md_text(s: str) -> str:
    """Data shown inside a Markdown surface, with its markup characters neutralised:
    a merchant called ``**1234`` is a name, not a bold run."""
    return str(s).translate(_MD_SPECIAL)


def md_code(s: str) -> str:
    """Data shown as inline code; a backtick in it would end the span early."""
    return f"`{str(s).replace('`', chr(39))}`"


def rows_key(prefix: str, *columns) -> str:
    """A widget key for a table showing exactly these rows. Streamlit keeps ticks and edits
    by row position, so a table whose rows change under one key hands them to other rows."""
    shown = "\x1e".join("\x1f".join(map(str, column)) for column in columns)
    return f"{prefix}_{hashlib.sha1(shown.encode()).hexdigest()[:12]}"


def humanize_atom(s: str | None) -> str:
    """Render an atom code for display: underscores -> spaces (line-breakable)."""
    if not s:
        return ""
    return str(s).replace("_", " ")


# Categorization-provenance badges: who last set this row's category.
# Blank step = Plaid's own category, never changed by the pipeline.
PROVENANCE_BADGES = {
    "mechanical": "rule",
    "llm": "LLM",
    "review": "review",
    "manual": "manual",
}


def category_pair(primary, detailed) -> str:
    detail = str(detailed).removeprefix(f"{primary}_")
    return f"{humanize_atom(primary).capitalize()} / {humanize_atom(detail).lower()}"


RULE_REASONS = {
    "memory:name": "learned from this merchant's name",
    "memory:entity_id": "learned from this merchant",
    "pos": "description starts with {upper}*",
    "website": "website is {raw}",
    "keyword": "description mentions “{raw}”",
}


def rule_reason(reason: str) -> str:
    """A transformer rule name in plain words; anything else (an audit's prose) as given."""
    kind, _, value = reason.partition(":")
    template = RULE_REASONS.get(reason) or RULE_REASONS.get(kind)
    return template.format(raw=value, upper=value.upper()) if template else reason


def provenance_why(step: str | None, reason: str | None,
                   review_pending: bool = False) -> str:
    """One-cell 'why this category' label: badge + the rule name / intent id."""
    parts = []
    badge = PROVENANCE_BADGES.get(str(step or ""))
    if badge:
        parts.append(f"{badge} · {reason}" if reason else badge)
    if review_pending:
        parts.append("suggestion pending")
    return "  ".join(parts)


def blank_if_missing(v):
    """None / NaN / 'None' -> '' so image columns don't print the word None."""
    if v is None:
        return ""
    if isinstance(v, float) and pd.isna(v):
        return ""
    if isinstance(v, str) and v.strip().lower() in ("none", "nan", ""):
        return ""
    return v


_INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_for_csv(df: pd.DataFrame) -> pd.DataFrame:
    """Guard against CSV/spreadsheet formula injection (security baseline).

    Any string cell starting with =, +, -, @, tab or CR is prefixed with a
    single quote so it cannot execute when opened in Excel/Sheets.
    """
    out = df.copy()
    for col in out.columns:
        if out[col].dtype == object:
            out[col] = out[col].map(
                lambda v: "'" + v if isinstance(v, str) and v.startswith(_INJECTION_PREFIXES) else v
            )
    return out
