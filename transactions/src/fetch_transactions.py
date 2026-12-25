"""Fetch all transactions from every linked Plaid Item into one transactions.csv.

Uses /transactions/sync (cursor-based, incremental). Keeps a local store keyed
by transaction_id and applies each sync's added / modified / removed deltas, so
the CSV always reflects current state and is automatically de-duplicated.

Run:  ./venv/bin/python fetch_transactions.py
Safe to re-run / schedule — only new or changed transactions are pulled.
"""
import argparse
import json
import sys
import time

import persister
from plaid.exceptions import ApiException
from plaid.model.transactions_sync_request import TransactionsSyncRequest
from plaid.model.transactions_sync_request_options import TransactionsSyncRequestOptions

from .overfetch import overfetch_due, run_overfetch
from .persist_runner import run_persist
from .plaid_client import (
    CHECKPOINT_PRESET,
    CSV_FILE,
    RAW_FILE,
    get_client,
    load_cursors,
    load_raw_store,
    load_tokens,
    normalize_txn,
    save_cursor,
    save_raw_store,
)
from .projection import get_account_meta, write_csv

# First sync after linking: Plaid may still be pulling history. Retry a few times.
FIRST_RUN_RETRIES = 4
FIRST_RUN_DELAY_S = 5
MAX_SYNC_RESTARTS = 3
_MUTATED_DURING_PAGINATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"


def api_error_code(e: ApiException) -> str:
    """Best-effort Plaid ``error_code`` from an ApiException (fail-soft to the status).

    Plaid puts a JSON body on the exception; the error_code (e.g. ITEM_LOGIN_REQUIRED)
    is the actionable part for the end-of-run report. Anything unparseable degrades to
    the HTTP status rather than raising inside error handling.
    """
    try:
        return json.loads(e.body).get("error_code") or f"HTTP {e.status}"
    except (AttributeError, ValueError, TypeError):
        return f"HTTP {getattr(e, 'status', '?')}"


def report_failed_items(failed: list[str], n_tokens: int, *, allow: bool) -> None:
    """Loudly report Items that contributed NO data, and (unless ``allow``) exit non-zero.

    Expired bank consent (ITEM_LOGIN_REQUIRED) otherwise looks exactly like "no new
    spending". Called AFTER the durable persist, so the healthy Items' data is already
    saved and synced: the non-zero exit stops the *pipeline* (and fires the deploy alert),
    it doesn't discard this run's work.
    """
    if not failed:
        return
    persister.issues.report(f"No data this run from {len(failed)} of {n_tokens} linked bank(s): "
                            f"{', '.join(failed)}.")
    print(
        f"\n{'✖' if not allow else '⚠'} fetch: {len(failed)} of {n_tokens} linked "
        f"bank(s) returned NO data this run:\n"
        + "\n".join(f"    - {f}" for f in failed)
        + "\n  Transactions from the healthy bank(s) were saved and persisted, but this "
          "run is INCOMPLETE — a silent gap here is indistinguishable from a month with "
          "no spending.\n  If consent expired, read \"When a bank's consent expires\" in "
          "transactions/README.md before linking it again: that duplicates its history.",
        file=sys.stderr,
    )
    if allow:
        print("  (--allow-item-errors: continuing anyway.)", file=sys.stderr)
        return
    raise SystemExit(1)


def filter_tokens(tokens: list, user: str | None) -> list:
    """Restrict the token list to one user's Items (--user); None means everyone."""
    if user is None:
        return tokens
    known = sorted({t["owner"] for t in tokens})
    if user not in known:
        raise SystemExit(f"Unknown user {user!r} — known users: {', '.join(known)}")
    return [t for t in tokens if t["owner"] == user]


def sync_item(client, entry, raw_store) -> dict:
    """Pull all pending deltas for one Item; mutate `raw_store` (full raw objects) in place.

    Every stored record is stamped with ``txn_owner`` (the linking user, from the token
    entry) so ownership survives in the data itself, not just in tokens.json.
    """
    item_id = entry["item_id"]
    access_token = entry["access_token"]
    owner = entry["owner"]

    start_cursor = cursor = load_cursors().get(item_id)
    counts = {"added": 0, "modified": 0, "removed": 0}
    first_call = cursor is None
    restarts = 0

    while True:
        options = TransactionsSyncRequestOptions(include_personal_finance_category=True)
        kwargs = dict(access_token=access_token, options=options)
        if cursor:
            kwargs["cursor"] = cursor
        try:
            resp = client.transactions_sync(TransactionsSyncRequest(**kwargs))
        except ApiException as e:
            if api_error_code(e) != _MUTATED_DURING_PAGINATION:
                raise
            # Plaid voids every page since start_cursor, so checkpointed progress goes too.
            # Re-applying a page is harmless: the store is keyed by transaction_id.
            save_cursor(item_id, start_cursor)
            if restarts == MAX_SYNC_RESTARTS:
                raise
            restarts += 1
            cursor = start_cursor
            counts = dict.fromkeys(counts, 0)
            continue

        # First-run history may not be ready yet — empty + has_more False. Retry.
        if (
            first_call
            and not resp["added"]
            and not resp["has_more"]
            and not resp["next_cursor"]
        ):
            return {**counts, "_retry": True}
        first_call = False

        for txn in resp["added"]:
            raw_store[txn["transaction_id"]] = {**normalize_txn(txn.to_dict()),
                                                "txn_owner": owner}
            counts["added"] += 1
        for txn in resp["modified"]:
            raw_store[txn["transaction_id"]] = {**normalize_txn(txn.to_dict()),
                                                "txn_owner": owner}
            counts["modified"] += 1
        for removed in resp["removed"]:
            if raw_store.pop(removed["transaction_id"], None) is not None:
                counts["removed"] += 1

        cursor = resp["next_cursor"]
        save_raw_store(raw_store, preset=CHECKPOINT_PRESET)  # before advancing cursor
        save_cursor(item_id, cursor)  # checkpoint after every page

        if not resp["has_more"]:
            break

    return counts


def _parse_args(argv=None):
    p = argparse.ArgumentParser(description="Fetch Plaid transactions into transactions.csv.")
    # Durable persist (reconcile + Drive sync via the persister library). On by default.
    persist = p.add_mutually_exclusive_group()
    persist.add_argument("--persist", dest="persist", action="store_true", default=True,
                         help="after syncing, reconcile + persist the durable store (default).")
    persist.add_argument("--no-persist", dest="persist", action="store_false",
                         help="skip the durable persist step (sync + local CSV only).")
    p.add_argument("--no-drive", dest="drive", action="store_false", default=True,
                   help="persist locally but do NOT sync to Google Drive (no data egress).")
    p.add_argument("--no-refetch", dest="refetch", action="store_false", default=True,
                   help="do not run the /transactions/get repair fetch on reconcile conflicts.")
    # Safety-net overfetch: full 90-day /transactions/get every 30 days (default: auto).
    over = p.add_mutually_exclusive_group()
    over.add_argument("--overfetch", dest="overfetch", action="store_true", default=None,
                      help="force the 90-day safety-net overfetch now "
                           "(default: automatically every 30 days).")
    over.add_argument("--no-overfetch", dest="overfetch", action="store_false",
                      help="skip the safety-net overfetch even if due.")
    p.add_argument("--user", default=None, metavar="NAME",
                   help="sync only this user's linked banks (default: everyone's).")
    p.add_argument("--allow-item-errors", action="store_true",
                   help="exit 0 even when a linked Item returned no data (default: a "
                        "failed Item exits non-zero AFTER persisting the healthy ones, "
                        "so an expired bank consent can't pass as a clean run).")
    return p.parse_args(argv)


def main(argv=None):
    args = _parse_args(argv)

    client = get_client()
    all_tokens = load_tokens()
    if not all_tokens:
        print("No linked banks yet. Run app.py --user <name> and link a bank first.")
        return
    tokens = filter_tokens(all_tokens, args.user)

    # Everyone's accounts, whatever --user says: transactions.csv holds everyone's rows.
    account_meta = get_account_meta(client, all_tokens)
    raw_store = load_raw_store()
    print(f"Syncing {len(tokens)} linked bank(s)…\n")

    # Items that contributed nothing this run — reported loudly at the end (and, by
    # default, exited non-zero on) so a broken bank can't hide inside a green run.
    failed: list[str] = []

    for entry in tokens:
        institution = entry["institution"]
        try:
            counts = sync_item(client, entry, raw_store)
            attempt = 0
            while counts.get("_retry") and attempt < FIRST_RUN_RETRIES:
                attempt += 1
                print(
                    f"  {institution}: history not ready, retrying "
                    f"({attempt}/{FIRST_RUN_RETRIES})…"
                )
                time.sleep(FIRST_RUN_DELAY_S)
                counts = sync_item(client, entry, raw_store)
            if counts.get("_retry"):
                print(f"  {institution}: still no data — try again in a few minutes.")
                failed.append(f"{institution} (history still not ready after "
                              f"{FIRST_RUN_RETRIES} retries)")
                continue
            print(
                f"  {institution}: +{counts['added']} added, "
                f"{counts['modified']} modified, {counts['removed']} removed"
            )
        except ApiException as e:
            print(f"  {institution}: API error — {e.body}", file=sys.stderr)
            failed.append(f"{institution} ({api_error_code(e)})")

    # Safety-net overfetch (every ~30 days): re-fetch the last 90 days via
    # /transactions/get and correct the raw store BEFORE it is saved/projected, so the
    # normal persist step below propagates any corrections to the durable store + Drive.
    if overfetch_due(args.overfetch):
        print("\nRunning 90-day safety-net overfetch…")
        run_overfetch(client, tokens, raw_store,
                      covers_every_item=len(tokens) == len(all_tokens))

    save_raw_store(raw_store)
    write_csv(raw_store, account_meta)
    size_kb = RAW_FILE.stat().st_size / 1024 if RAW_FILE.exists() else 0
    print(f"\nWrote {len(raw_store)} transactions to {CSV_FILE}")
    print(f"Raw archive: {RAW_FILE.name} ({size_kb:.0f} KB compressed)")

    if args.persist:
        print("\nPersisting durable store…")
        run_persist(do_drive=args.drive, allow_refetch=args.refetch)

    # Last, so the healthy Items' data is already durable + synced before a failure
    # stops the caller (the finance_pipeline orchestrator halts on a non-zero exit).
    report_failed_items(failed, len(tokens), allow=args.allow_item_errors)


if __name__ == "__main__":
    main()
