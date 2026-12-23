"""Enrich CanonicalTransaction[] into the analysis cube (a pandas DataFrame).

Resolves taxonomy tags, finalizes flow (applying exclusions), derives the flat
facets (person, geo, recurrence, channel, account_type, time) and stores
category/geo/time BOTH as level columns (fast group-by) and as *_path LIST
columns (tree walking / top-K) per PLAN.md §7.4.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from fnmatch import fnmatchcase
from statistics import median

import pandas as pd

from models import CanonicalTransaction
from taxonomy import Taxonomy

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


INCOME_TIER0 = "Income"


def _norm_merchant(name: str | None) -> str:
    if not name:
        return ""
    return _NON_ALNUM.sub("_", name.strip().lower()).strip("_")


def _resolve_date(t: CanonicalTransaction) -> str | None:
    for candidate in (t.authorized_date, t.posted_date):
        try:
            return date.fromisoformat(str(candidate)[:10]).isoformat()
        except ValueError:
            continue
    return None


def _time_dims(iso: str | None) -> dict:
    if not iso:
        return dict(year=None, quarter=None, month=None, week=None, dow=None, path=[])
    try:
        d = datetime.strptime(iso[:10], "%Y-%m-%d").date()
    except ValueError:
        return dict(year=None, quarter=None, month=None, week=None, dow=None, path=[])
    q = f"Q{(d.month - 1) // 3 + 1}"
    iso_year, iso_week, _ = d.isocalendar()
    week = f"{iso_year}-W{iso_week:02d}"
    month = f"{d.year}-{d.month:02d}"
    dow = d.strftime("%a")
    # `week` is an ISO week and so is NOT a refinement of the calendar month above
    # it — most weeks straddle two months, and the week of Jan 1 often belongs to the
    # previous ISO year — so it stays out of the hierarchical path and is only ever
    # grouped on its own, where its self-contained label is unambiguous.
    return dict(
        year=d.year, quarter=q, month=month, week=week, dow=dow,
        path=[str(d.year), q, month, dow],
    )


def _geo_dims(t: CanonicalTransaction) -> dict:
    loc = t.location or {}
    country = loc.get("country")
    currency = (t.currency or "USD").upper()
    international = (country not in (None, "US")) or (currency != "USD")
    scope = "International" if international else "Domestic"
    country_label = country or ("US" if not international else "Unknown")
    city = loc.get("city") or "Unknown"
    return dict(
        scope=scope, country=country_label, city=city,
        path=[scope, country_label, city],
    )


def merchant_dims(t: CanonicalTransaction) -> dict:
    name = t.merchant_name
    brand = None
    if not name and t.counterparties:
        cp = t.counterparties[0] or {}
        name = cp.get("name")
        brand = cp.get("name")
    label = name or (t.name or "Unknown")
    # A row Plaid gave no merchant falls back to its own description for identity:
    # one shared id would merge every such row into a single bogus merchant.
    mid = t.merchant_entity_id or _norm_merchant(name) or _norm_merchant(t.name) or "unknown"
    return dict(id=mid, name=label, brand=brand or name)


_BILL_ATOMS = ("RENT_AND_UTILITIES_*", "LOAN_PAYMENTS_*", "GENERAL_SERVICES_INSURANCE")
_PERIODS = ((7, 3), (14, 4), (30, 6), (90, 12))
_MIN_GAPS_ON_CADENCE = 0.7
# A bill is paid when the payer gets to it, so its dates wander more than a subscription's.
_MIN_GAPS_ON_CADENCE_BILL = 0.5
_FIXED_MAX_DEVIATION = 0.15


def _regular_cadence(days: list[date], min_on_cadence: float) -> bool:
    """A median gap near a billing period, tolerating a stray payment that splits one gap."""
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    if len(gaps) < 2:
        return False
    med = median(gaps)
    tolerance = next((tol for period, tol in _PERIODS if abs(med - period) <= tol), None)
    if tolerance is None:
        return False
    return sum(abs(g - med) <= tolerance for g in gaps) / len(gaps) >= min_on_cadence


def _fixed_amount(charges: list[float]) -> bool:
    """Similar charges, ignoring the largest of four or more: a setup fee is not the bill."""
    kept = sorted(charges)[:-1] if len(charges) >= 4 else charges
    mid = median(kept)
    return bool(mid) and median(abs(c - mid) for c in kept) / mid < _FIXED_MAX_DEVIATION


def _detect_recurrence(df: pd.DataFrame) -> pd.DataFrame:
    """``recurrence`` (recurring / one-off) and ``recurrence_amount`` (fixed / variable,
    empty for one-off) per row. A varying amount only counts on a bill: a restaurant
    visited monthly is not a subscription."""
    out = pd.DataFrame({"recurrence": "one-off", "recurrence_amount": ""}, index=df.index, dtype="object")
    spend = df[(df["flow"] == "spend") & ~df["refund"]]
    for mid, grp in spend.groupby("merchant_id"):
        if mid in ("", "unknown"):
            continue
        by_day = grp.dropna(subset=["date_resolved"]).assign(
            _day=lambda g: g["date_resolved"].str[:10]).groupby("_day")["abs_amount"].sum().sort_index()
        days = [datetime.strptime(d, "%Y-%m-%d").date() for d in by_day.index]
        is_bill = any(fnmatchcase(str(grp["atom"].mode().iat[0]), pattern) for pattern in _BILL_ATOMS)
        if not _regular_cadence(days, _MIN_GAPS_ON_CADENCE_BILL if is_bill else _MIN_GAPS_ON_CADENCE):
            continue
        if _fixed_amount(by_day.tolist()):
            kind = "fixed"
        elif is_bill:
            kind = "variable"
        else:
            continue
        out.loc[grp.index, "recurrence"] = "recurring"
        out.loc[grp.index, "recurrence_amount"] = kind
    return out


def _apply_merchant_aliases(df: pd.DataFrame, aliases: dict[str, tuple[str, str]]) -> None:
    absorbed = df["merchant_id"].isin(aliases)
    if not absorbed.any():
        return
    kept = df.loc[absorbed, "merchant_id"].map(aliases)
    df.loc[absorbed, "merchant_id"] = kept.str[0]
    df.loc[absorbed, "merchant"] = kept.str[1]
    df.loc[absorbed, "category_path"] = df.loc[absorbed].apply(
        lambda row: row["category_path"][:-1] + [row["merchant"]], axis=1)


def enrich(
    txns: list[CanonicalTransaction],
    taxonomy: Taxonomy,
    accounts: dict[str, dict] | None = None,
    merchant_aliases: dict[str, tuple[str, str]] | None = None,
) -> pd.DataFrame:
    accounts = accounts or {}
    records: list[dict] = []

    for t in txns:
        acct = accounts.get(t.account_id or "", {})
        if acct.get("include") is False:
            continue

        tags = taxonomy.resolve(
            t.pfc_detailed, t.pfc_primary, t.merchant_name, t.merchant_entity_id
        )
        # finalize flow: exclusions win; money in under an income category is
        # income; money in under any other category is a refund, which nets against
        # that category's spend rather than inflating income and spending both.
        abs_amt = abs(t.amount)
        refund = False
        if tags.excluded:
            flow = "excluded"
        elif t.direction == "in" and tags.tier0 == INCOME_TIER0:
            flow = "income"
        else:
            flow = "spend"
            refund = t.direction == "in"
        m = merchant_dims(t)
        g = _geo_dims(t)
        iso = _resolve_date(t)
        tm = _time_dims(iso)
        raw = t.raw or {}

        records.append(
            {
                "transaction_id": t.transaction_id,
                "account_id": t.account_id,
                "name": t.name,
                "description": t.merchant_name or t.name or raw.get("original_description") or "",
                "amount": t.amount,
                "abs_amount": abs_amt,
                "flow": flow,
                "spend": (-abs_amt if refund else abs_amt) if flow == "spend" else 0.0,
                "refund": refund,
                # what a transaction table shows: negative for a refund
                "display_amount": -abs_amt if refund else abs_amt,
                "income": abs_amt if flow == "income" else 0.0,
                "count": 1,
                # category dims — level columns + path
                "tier0": tags.tier0,
                "tier1": tags.tier1,
                "tier2": tags.tier2,
                "atom": tags.atom,
                "merchant_id": m["id"],
                "merchant": m["name"],
                "merchant_brand": m["brand"],
                "category_path": tags.category_path + [m["name"]],
                "necessity": tags.tier0,
                "unmapped": tags.unmapped,
                "pfc_primary": t.pfc_primary,
                "pfc_detailed": t.pfc_detailed,
                "confidence": t.pfc_confidence or "UNKNOWN",
                "geo_scope": g["scope"],
                "geo_country": g["country"],
                "geo_city": g["city"],
                "geo_path": g["path"],
                "date_resolved": iso,
                "year": tm["year"],
                "quarter": tm["quarter"],
                "month": tm["month"],
                "week": tm["week"],
                "dow": tm["dow"],
                "time_path": tm["path"],
                # facets — the record's own owner stamp (collector-written) wins;
                # accounts.yaml `person` is the fallback for un-stamped history. A shared
                # card's link owner is not who spends on it, so an account's `spender`
                # beats both.
                "person": acct.get("spender") or t.owner or acct.get("person", "Unknown"),
                "channel": t.payment_channel or "unknown",
                "account_type": acct.get("type", "unknown"),
                "account_name": acct.get("name", (t.account_id or "?")[:8]),
                "institution": acct.get("institution", "Unknown"),
                "logo_url": t.logo_url,
                "website": t.website,
                "pending": t.pending,
                # categorization provenance (transformer columns riding on raw; blank
                # when the archive is the uncorrected feed or the row was never changed)
                "category_update_step": raw.get("category_update_step") or "",
                "category_update_reason": raw.get("category_update_reason") or "",
                "category_update_confidence": raw.get("category_update_confidence") or "",
                "original_pf_primary": raw.get("original_pf_category_primary"),
                "original_pf_detailed": raw.get("original_pf_category_detailed"),
                "review_pending": raw.get("category_review_flag") == "1",
                "review_primary": raw.get("category_review_primary") or "",
                "review_detailed": raw.get("category_review_detailed") or "",
                "review_reason": raw.get("category_review_reason") or "",
                "review_source": raw.get("category_review_source") or "",
            }
        )

    df = pd.DataFrame.from_records(records)
    if df.empty:
        return df
    _apply_merchant_aliases(df, merchant_aliases or {})
    df[["recurrence", "recurrence_amount"]] = _detect_recurrence(df)
    return df
