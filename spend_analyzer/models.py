"""Source-agnostic data contracts shared across stages.

The ``CanonicalTransaction`` is the stable seam between INGEST and ANALYZE
Keep it source-agnostic: nothing Plaid-specific should
leak past normalization except inside the retained ``raw`` blob.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class CanonicalTransaction:
    transaction_id: str
    account_id: Optional[str]
    institution: Optional[str] = None
    owner: Optional[str] = None              # who the linked Item belongs to (txn_owner)

    posted_date: Optional[str] = None        # ISO yyyy-mm-dd
    authorized_date: Optional[str] = None     # ISO yyyy-mm-dd (often null in data)

    # money (Plaid convention: amount > 0 == money OUT)
    amount: float = 0.0

    name: Optional[str] = None
    merchant_name: Optional[str] = None
    merchant_entity_id: Optional[str] = None

    # Plaid personal_finance_category
    pfc_primary: Optional[str] = None
    pfc_detailed: Optional[str] = None
    pfc_confidence: Optional[str] = None

    # rich signals (retained for synthesized categories / facets)
    counterparties: list = field(default_factory=list)
    payment_channel: Optional[str] = None
    logo_url: Optional[str] = None

    pending: bool = False
    pending_transaction_id: Optional[str] = None

    # ingest-computed
    direction: str = "out"          # "out" (amount>0) | "in" (amount<0)

    # the original object, retained losslessly
    raw: dict = field(default_factory=dict)
