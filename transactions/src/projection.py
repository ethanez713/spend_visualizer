"""The flat CSV view of the raw store: one wide row per transaction.

Intentionally wide: every populated field Plaid returns (nested objects flattened,
``counterparties`` also kept whole as JSON) plus the account metadata, which is joined
here and never stored in the records themselves.
"""
import json

import persister
from plaid.exceptions import ApiException
from plaid.model.accounts_get_request import AccountsGetRequest

from .plaid_client import CSV_FILE

CSV_COLUMNS = [
    # --- account identity (from /accounts/get) ---
    "institution",
    "txn_owner",            # who the Item belongs to (stamped at fetch from tokens.json)
    "account_id",
    "account_name",
    "account_mask",
    "account_official_name",
    "account_type",
    "account_subtype",
    "transaction_id",
    "pending",
    "pending_transaction_id",
    "date",                 # posted date
    "authorized_date",      # when the purchase was actually authorized
    "datetime",             # posted timestamp (when available)
    "authorized_datetime",  # authorization timestamp (when available)
    "name",
    "original_description",
    "merchant_name",
    "merchant_entity_id",   # stable merchant id — group-by-merchant without string matching
    "website",
    "logo_url",
    "amount",
    "iso_currency_code",
    "unofficial_currency_code",
    "payment_channel",
    "transaction_type",
    "transaction_code",
    "check_number",
    "account_owner",
    # --- categorization (personal_finance_category) ---
    "pf_category_primary",
    "pf_category_detailed",
    "pf_category_confidence",
    "pf_category_version",
    "pf_category_icon_url",
    "location_address",
    "location_city",
    "location_region",
    "location_postal_code",
    "location_country",
    "location_lat",
    "location_lon",
    "location_store_number",
    # --- payment metadata (checks / ACH / transfers) ---
    "payment_reference_number",
    "payment_ppd_id",
    "payment_payee",
    "payment_by_order_of",
    "payment_payer",
    "payment_method",
    "payment_processor",
    "payment_reason",
    # --- counterparties (primary flattened + full list as JSON) ---
    "counterparty_name",
    "counterparty_type",
    "counterparty_entity_id",
    "counterparty_confidence",
    "counterparties_json",
]

def _v(x):
    """CSV-safe scalar: None -> '', date/datetime -> ISO string, else as-is."""
    if x is None:
        return ""
    if isinstance(x, bool):
        return x
    if hasattr(x, "isoformat"):
        return x.isoformat()
    return x


def _g(obj, key):
    """Safe get from a (possibly None) Plaid model / dict."""
    if obj is None:
        return None
    return obj.get(key)


def get_account_meta(client, tokens) -> dict:
    """account_id -> {institution, account_name, account_mask, official_name, type, subtype}."""
    meta = {}
    for t in tokens:
        try:
            resp = client.accounts_get(AccountsGetRequest(access_token=t["access_token"]))
            for a in resp["accounts"]:
                meta[a["account_id"]] = {
                    "institution": t["institution"],
                    "account_name": _v(a.get("name")),
                    "account_mask": _v(a.get("mask")),
                    "account_official_name": _v(a.get("official_name")),
                    "account_type": _v(str(a.get("type")) if a.get("type") else ""),
                    "account_subtype": _v(str(a.get("subtype")) if a.get("subtype") else ""),
                }
        except ApiException as e:
            persister.issues.report(f"Account names for {t['institution']} could not be fetched: "
                                    f"{e.body}")
    return meta


def txn_to_row(txn, account_meta: dict) -> dict:
    """Project one raw transaction dict (Plaid object as dict) into a flat CSV row."""
    pfc = txn.get("personal_finance_category")
    loc = txn.get("location")
    pm = txn.get("payment_meta")
    cps = txn.get("counterparties") or []
    primary_cp = cps[0] if cps else None
    cp_type = _g(primary_cp, "type")  # guard on the value, not the dict (avoids "None")
    acct = account_meta.get(txn.get("account_id"), {})

    return {
        "institution": acct.get("institution", ""),
        "txn_owner": _v(txn.get("txn_owner")),
        "account_id": _v(txn.get("account_id")),
        "account_name": acct.get("account_name", ""),
        "account_mask": acct.get("account_mask", ""),
        "account_official_name": acct.get("account_official_name", ""),
        "account_type": acct.get("account_type", ""),
        "account_subtype": acct.get("account_subtype", ""),

        "transaction_id": _v(txn.get("transaction_id")),
        "pending": _v(txn.get("pending")),
        "pending_transaction_id": _v(txn.get("pending_transaction_id")),
        "date": _v(txn.get("date")),
        "authorized_date": _v(txn.get("authorized_date")),
        "datetime": _v(txn.get("datetime")),
        "authorized_datetime": _v(txn.get("authorized_datetime")),
        "name": _v(txn.get("name")),
        "original_description": _v(txn.get("original_description")),
        "merchant_name": _v(txn.get("merchant_name")),
        "merchant_entity_id": _v(txn.get("merchant_entity_id")),
        "website": _v(txn.get("website")),
        "logo_url": _v(txn.get("logo_url")),
        "amount": _v(txn.get("amount")),
        "iso_currency_code": _v(txn.get("iso_currency_code")),
        "unofficial_currency_code": _v(txn.get("unofficial_currency_code")),
        "payment_channel": _v(txn.get("payment_channel")),
        "transaction_type": _v(txn.get("transaction_type")),
        "transaction_code": _v(txn.get("transaction_code")),
        "check_number": _v(txn.get("check_number")),
        "account_owner": _v(txn.get("account_owner")),

        "pf_category_primary": _v(_g(pfc, "primary")),
        "pf_category_detailed": _v(_g(pfc, "detailed")),
        "pf_category_confidence": _v(_g(pfc, "confidence_level")),
        "pf_category_version": _v(_g(pfc, "version")),
        "pf_category_icon_url": _v(txn.get("personal_finance_category_icon_url")),

        "location_address": _v(_g(loc, "address")),
        "location_city": _v(_g(loc, "city")),
        "location_region": _v(_g(loc, "region")),
        "location_postal_code": _v(_g(loc, "postal_code")),
        "location_country": _v(_g(loc, "country")),
        "location_lat": _v(_g(loc, "lat")),
        "location_lon": _v(_g(loc, "lon")),
        "location_store_number": _v(_g(loc, "store_number")),

        "payment_reference_number": _v(_g(pm, "reference_number")),
        "payment_ppd_id": _v(_g(pm, "ppd_id")),
        "payment_payee": _v(_g(pm, "payee")),
        "payment_by_order_of": _v(_g(pm, "by_order_of")),
        "payment_payer": _v(_g(pm, "payer")),
        "payment_method": _v(_g(pm, "payment_method")),
        "payment_processor": _v(_g(pm, "payment_processor")),
        "payment_reason": _v(_g(pm, "reason")),

        "counterparty_name": _v(_g(primary_cp, "name")),
        "counterparty_type": str(cp_type) if cp_type is not None else "",
        "counterparty_entity_id": _v(_g(primary_cp, "entity_id")),
        "counterparty_confidence": _v(_g(primary_cp, "confidence_level")),
        # cps are already plain dicts (raw store holds to_dict()ed objects).
        "counterparties_json": json.dumps(cps, default=str) if cps else "",
    }


def write_csv(raw_store: dict, account_meta: dict):
    persister.derive_csv(raw_store, str(CSV_FILE), CSV_COLUMNS,
                         row_fn=lambda txn: txn_to_row(txn, account_meta))
