"""Tests for sync_item: the cursor-based added/modified/removed delta loop.

Uses a fake Plaid client that returns canned sync pages, so the loop logic
(deltas, de-dup, pagination, first-run retry) is exercised without any network.
"""
import json

import pytest
from plaid.exceptions import ApiException

from src.fetch_transactions import MAX_SYNC_RESTARTS, filter_tokens, sync_item
from src.plaid_client import load_cursors, save_cursor

ENTRY = {"item_id": "it1", "access_token": "tok", "owner": "u1"}


class FakeTxn(dict):
    """A transaction that supports both txn['x'] and txn.to_dict(), like Plaid's."""
    def to_dict(self):
        return dict(self)


class FakeClient:
    """Serves ``pages`` in order; an exception among them is raised instead."""
    def __init__(self, pages):
        self._pages = list(pages)
        self.cursors = []

    @property
    def calls(self):
        return len(self.cursors)

    def transactions_sync(self, request):
        self.cursors.append(request.to_dict().get("cursor"))
        page = self._pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page


def _api_error(code):
    e = ApiException(status=400, reason=code)
    e.body = json.dumps({"error_code": code})
    return e


MUTATED = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"


def _page(added=(), modified=(), removed=(), has_more=False, next_cursor="c"):
    return {
        "added": list(added),
        "modified": list(modified),
        "removed": [{"transaction_id": rid} for rid in removed],
        "has_more": has_more,
        "next_cursor": next_cursor,
    }


def given_added_modified_removed_when_sync_then_store_and_counts_update(state):
    raw_store = {"old": {"transaction_id": "old", "date": "2026-01-01"}}
    pages = [_page(
        added=[FakeTxn(transaction_id="a1", date="2026-01-02"),
               FakeTxn(transaction_id="a2", date="2026-01-03")],
        modified=[FakeTxn(transaction_id="m1", date="2026-01-04")],
        removed=["old"],
        next_cursor="cur1",
    )]
    counts = sync_item(FakeClient(pages), ENTRY, raw_store)

    assert counts == {"added": 2, "modified": 1, "removed": 1}
    assert set(raw_store) == {"a1", "a2", "m1"}
    assert load_cursors()["it1"] == "cur1"  # cursor checkpointed
    # Every stored record (added AND modified) carries the linking user's stamp.
    assert all(raw_store[t]["txn_owner"] == "u1" for t in ("a1", "a2", "m1"))


def given_removed_id_absent_when_sync_then_not_counted(state):
    raw_store = {}
    pages = [_page(removed=["ghost"], next_cursor="cur1")]
    counts = sync_item(FakeClient(pages), ENTRY, raw_store)
    assert counts["removed"] == 0
    assert raw_store == {}


def given_plaid_object_values_when_sync_then_store_is_json_native(state):
    # Plaid models carry datetime objects; the store must hold only JSON-native
    # values so records from sync and from the archive are interchangeable
    # (sortable together, identical content hashes for reconcile).
    import datetime
    raw_store = {}
    pages = [_page(added=[FakeTxn(
        transaction_id="a1",
        date=datetime.date(2026, 1, 2),
        authorized_datetime=datetime.datetime(2026, 1, 1, 12, 30),
    )], next_cursor="cur1")]

    sync_item(FakeClient(pages), ENTRY, raw_store)

    assert raw_store["a1"]["date"] == "2026-01-02"
    assert raw_store["a1"]["authorized_datetime"] == "2026-01-01T12:30:00"


def given_first_run_history_not_ready_when_sync_then_retry_signal(state):
    # Empty page with no cursor on the first call => Plaid still pulling history.
    raw_store = {}
    pages = [_page(has_more=False, next_cursor="")]
    counts = sync_item(FakeClient(pages), ENTRY, raw_store)

    assert counts.get("_retry") is True
    assert raw_store == {}
    assert load_cursors() == {}  # nothing checkpointed on a retry


def given_user_filter_when_filter_tokens_then_only_their_items(state):
    tokens = [{"item_id": "i1", "owner": "u1"}, {"item_id": "i2", "owner": "u2"},
              {"item_id": "i3", "owner": "u1"}]
    assert [t["item_id"] for t in filter_tokens(tokens, "u1")] == ["i1", "i3"]
    assert filter_tokens(tokens, None) is tokens  # no filter → everyone


def given_unknown_user_when_filter_tokens_then_systemexit_lists_known(state):
    tokens = [{"item_id": "i1", "owner": "u1"}]
    with pytest.raises(SystemExit) as exc:
        filter_tokens(tokens, "nobody")
    assert "u1" in str(exc.value)  # error names the known users


def given_paginated_response_when_sync_then_all_pages_applied(state):
    raw_store = {}
    pages = [
        _page(added=[FakeTxn(transaction_id="p1", date="2026-01-01")],
              has_more=True, next_cursor="c1"),
        _page(added=[FakeTxn(transaction_id="p2", date="2026-01-02")],
              has_more=False, next_cursor="c2"),
    ]
    client = FakeClient(pages)
    counts = sync_item(client, ENTRY, raw_store)

    assert counts["added"] == 2
    assert set(raw_store) == {"p1", "p2"}
    assert client.calls == 2
    assert load_cursors()["it1"] == "c2"  # final cursor wins


def given_data_mutates_between_pages_when_sync_then_restarts_from_the_first_pages_cursor(state):
    save_cursor("it1", "start")
    raw_store = {}
    client = FakeClient([
        _page(added=[FakeTxn(transaction_id="p1", date="2026-01-01")],
              has_more=True, next_cursor="mid"),
        _api_error(MUTATED),
        _page(added=[FakeTxn(transaction_id="p1", date="2026-01-01"),
                     FakeTxn(transaction_id="p2", date="2026-01-02")], next_cursor="end"),
    ])

    counts = sync_item(client, ENTRY, raw_store)

    assert client.cursors == ["start", "mid", "start"]
    assert set(raw_store) == {"p1", "p2"}
    assert counts["added"] == 2
    assert load_cursors()["it1"] == "end"


def given_data_keeps_mutating_when_sync_then_raises_with_the_first_cursor_kept(state):
    # The next run must begin at the first page again, not at the abandoned middle one.
    save_cursor("it1", "start")
    pages = [_page(has_more=True, next_cursor="mid"), _api_error(MUTATED)] * (MAX_SYNC_RESTARTS + 1)

    with pytest.raises(ApiException):
        sync_item(FakeClient(pages), ENTRY, {})

    assert load_cursors()["it1"] == "start"


def given_other_api_error_between_pages_when_sync_then_progress_so_far_is_kept(state):
    save_cursor("it1", "start")
    pages = [_page(has_more=True, next_cursor="mid"), _api_error("INTERNAL_SERVER_ERROR")]

    with pytest.raises(ApiException):
        sync_item(FakeClient(pages), ENTRY, {})

    assert load_cursors()["it1"] == "mid"
