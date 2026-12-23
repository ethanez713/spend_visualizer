"""Who wins when signals disagree about a row: apply a change, flag it, or leave it."""
from __future__ import annotations

from collections import namedtuple

from .config import (
    FLAG_INTRA_PRIMARY_LATERALS,
    INFLOW_PRIMARIES,
    LLM_AUTHORITY,
    TRUSTED_CONFIDENCE_LEVELS,
)
from .rules import RuleHit
from .schema import confidence_of

# A resolved outcome for one row. ``action`` is one of:
#   "apply" — overwrite the category in place (record provenance).
#   "flag"  — leave the category; record a suggestion for human review.
#   "none"  — no disagreement; nothing to do.
Decision = namedtuple("Decision", "action primary detailed source reason confidence")


def sign_violation(amount, primary: str | None) -> bool:
    """True when categorizing a row with this ``amount`` under ``primary`` is sign-impossible.

    Plaid's amount convention: a POSITIVE amount is money LEAVING the account (a
    debit — purchase/payment/transfer-out); a NEGATIVE amount is money ARRIVING (a
    credit — refund/deposit/income). An INFLOW primary (``INCOME`` / ``TRANSFER_IN``,
    per ``config.INFLOW_PRIMARIES``) is money-in ONLY, so suggesting one for a positive
    amount cannot be right — the local model did exactly this, labelling outgoing
    brokerage BUY purchases ``INCOME_WAGES`` ("positive amount, indicating income"). We
    drop such suggestions before they reach the worklist.

    Deliberately one-directional: a NEGATIVE amount on a spend primary is NOT a
    violation (a refund legitimately keeps the merchant's spend category), so it is
    never suppressed here. A missing/non-numeric amount can't be judged → not a
    violation (let the suggestion flag and a human decide).
    """
    try:
        amt = float(amount)
    except (TypeError, ValueError):
        return False
    return amt > 0 and primary in INFLOW_PRIMARIES


def decide(record: dict, mech: RuleHit | None, llm_decision,
            *, authority: str = LLM_AUTHORITY) -> Decision:
    """Apply the tiered authority model (see ``config``) to one row.

    Order of authority:
      0. A sign-impossible suggestion (``sign_violation``: an INFLOW primary on an outgoing
         amount) is dropped, whoever made it.
      1. A mechanical ``trust="auto"`` rule (entity-id memory, specific COT* prefixes) that
         differs from the current category → APPLY in place.
      2. Otherwise, take the best DISAGREEING suggestion — the LLM's first (it saw the most
         context), else a loose mechanical ``trust="flag"`` rule.
      3. The LLM may AUTO-APPLY its suggestion only on an UNTRUSTED row (Plaid confidence not
         HIGH/VERY_HIGH) and only as far as ``LLM_AUTHORITY`` allows
         (``"final"`` always; ``"apply_when_high"`` only when the LLM is HIGH-confidence).
         Mechanical ``flag`` rules and trusted rows never auto-apply.
      4. A disagreeing suggestion that stays within the current tier-1 primary (an
         intra-primary lateral) is, by default, NOT flagged — it doesn't move tier-1 spend
         analysis (``config.FLAG_INTRA_PRIMARY_LATERALS``). Auto-applies (step 1/3) are
         exempt; only flags are suppressed.
      5. Anything else with a disagreeing suggestion → FLAG for review.
    """
    pfc = record.get("personal_finance_category") or {}
    cur = (pfc.get("primary"), pfc.get("detailed"))
    trusted = confidence_of(record) in TRUSTED_CONFIDENCE_LEVELS
    if mech is not None and sign_violation(record.get("amount"), mech.primary):
        mech = None

    # 1. Trusted mechanical rule — overwrite in place.
    if mech is not None and mech.trust == "auto" and (mech.primary, mech.detailed) != cur:
        return Decision("apply", mech.primary, mech.detailed, "mechanical",
                        mech.rule_name, mech.confidence)

    # 2. Best disagreeing suggestion. When the LLM ran it is the reviewer of record (it saw
    #    the mechanical suggestion), so its verdict governs: a disagreement is the
    #    suggestion; a concurrence with the current category means NO flag — even if a loose
    #    mechanical rule disagrees, the LLM already weighed and rejected it. The mechanical
    #    'flag' rule is the suggestion only when the LLM gave nothing (no-LLM run, or the
    #    model dropped this row).
    #    A sign-impossible LLM suggestion (e.g. INCOME on a positive/outgoing amount) is
    #    dropped here — treated like a concurrence, so it raises no flag and (per the
    #    LLM-of-record rule above) does not fall through to a mechanical suggestion either.
    sugg: Decision | None = None
    if llm_decision is not None:
        if ((llm_decision.primary, llm_decision.detailed) != cur
                and not sign_violation(record.get("amount"), llm_decision.primary)):
            sugg = Decision("flag", llm_decision.primary, llm_decision.detailed, "llm",
                            llm_decision.reason, llm_decision.confidence)
    elif mech is not None and (mech.primary, mech.detailed) != cur:
        sugg = Decision("flag", mech.primary, mech.detailed, "mechanical",
                        mech.rule_name, mech.confidence)

    if sugg is None:
        return Decision("none", cur[0], cur[1], "", "", "")

    # 3. Optionally let the LLM auto-apply on an untrusted row.
    if sugg.source == "llm" and not trusted:
        if authority == "final" or (
                authority == "apply_when_high" and str(sugg.confidence).upper() == "HIGH"):
            return sugg._replace(action="apply")

    # 4. Intra-tier-1 lateral: the suggestion keeps the current primary and only changes the
    #    detailed (e.g. FAST_FOOD↔RESTAURANT). It doesn't move tier-1 spend analysis, so by
    #    default it isn't worth a human review — suppress the flag. Auto-applies returned
    #    above are unaffected (an 'auto' grocery-phrase fix is intra-FOOD_AND_DRINK and
    #    must still apply); only FLAGS reach here. See config.FLAG_INTRA_PRIMARY_LATERALS.
    if not FLAG_INTRA_PRIMARY_LATERALS and sugg.primary == cur[0]:
        return Decision("none", cur[0], cur[1], "", "", "")

    # 5. Otherwise flag for human review.
    return sugg
