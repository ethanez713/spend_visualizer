"""Tests for plaid_client local-state helpers and client construction."""
import datetime

import pytest
from plaid.api import plaid_api

from src.plaid_client import (
    ARCHIVE_PRESET,
    CHECKPOINT_PRESET,
    add_token,
    get_client,
    load_cursors,
    load_raw_store,
    load_tokens,
    save_cursor,
    save_raw_store,
)


def given_secret_written_when_save_json_then_mode_is_0600(state):
    add_token("access-secret", "item_1", "Chase", "u1")
    mode = state.tokens.stat().st_mode & 0o777
    assert oct(mode) == "0o600"


def given_missing_file_when_load_then_default_returned(state):
    assert load_tokens() == []      # default []
    assert load_cursors() == {}     # default {}


def given_data_when_saved_then_round_trips(state):
    save_cursor("item_1", "cursor-abc")
    save_cursor("item_2", "cursor-def")
    assert load_cursors() == {"item_1": "cursor-abc", "item_2": "cursor-def"}


def given_new_items_when_add_token_then_appended_with_owner(state):
    add_token("tokA", "item_A", "Chase", "u1")
    add_token("tokB", "item_B", "Wells Fargo", "u2")
    tokens = load_tokens()
    assert [t["item_id"] for t in tokens] == ["item_A", "item_B"]
    assert [t["owner"] for t in tokens] == ["u1", "u2"]


def given_existing_item_when_add_token_then_updated_in_place(state):
    add_token("old-token", "item_A", "Chase", "u1")
    add_token("new-token", "item_A", "Chase (re-linked)", "u2")
    tokens = load_tokens()
    assert len(tokens) == 1
    assert tokens[0]["access_token"] == "new-token"
    assert tokens[0]["institution"] == "Chase (re-linked)"
    assert tokens[0]["owner"] == "u2"  # latest link wins


@pytest.mark.parametrize("bad", ["", "a b", "a/b", "../up", "name!", None])
def given_invalid_owner_when_add_token_then_systemexit(state, bad):
    # Owner names land in CLI args, the UI, and data records — reject anything
    # that isn't a plain identifier before it is persisted anywhere.
    with pytest.raises(SystemExit):
        add_token("tok", "item_A", "Chase", bad)
    assert load_tokens() == []  # nothing persisted


def given_ownerless_entry_when_load_tokens_then_systemexit_names_migration(state):
    # A pre-multi-user tokens file must fail loudly: a fetch over it would write
    # un-attributed records. The error points at the migration script.
    state.tokens.write_text(
        '[{"access_token": "tok", "item_id": "item_A", "institution": "Chase"}]')
    with pytest.raises(SystemExit) as exc:
        load_tokens()
    assert "migrate_multiuser" in str(exc.value)


def given_ownerless_entry_when_load_tokens_tolerant_then_returned(state):
    # The link flow (and the migration itself) must still read a pre-migration file.
    state.tokens.write_text(
        '[{"access_token": "tok", "item_id": "item_A", "institution": "Chase"}]')
    tokens = load_tokens(require_owner=False)
    assert len(tokens) == 1 and "owner" not in tokens[0]


def given_store_when_saved_then_loads_identically(state):
    store = {
        "t2": {"transaction_id": "t2", "date": "2026-01-02", "amount": 5.0},
        "t1": {"transaction_id": "t1", "date": "2026-01-01", "amount": 9.0},
    }
    save_raw_store(store)
    loaded = load_raw_store()
    assert loaded == store


def given_no_archive_when_load_raw_store_then_empty(state):
    assert load_raw_store() == {}


def given_store_when_saved_then_archive_is_owner_only(state, permissive_umask):
    save_raw_store({"t1": {"transaction_id": "t1", "date": "2026-01-01"}})
    assert oct(state.raw.stat().st_mode & 0o777) == "0o600"


def given_checkpoint_preset_when_saved_then_still_reloads(state):
    """A cheap checkpoint is only worth anything if a crashed run can reload it."""
    store = {"t1": {"transaction_id": "t1", "date": "2026-01-01", "amount": 9.0}}
    save_raw_store(store, preset=CHECKPOINT_PRESET)
    assert load_raw_store() == store
    save_raw_store(store, preset=ARCHIVE_PRESET)
    assert load_raw_store() == store


def given_mixed_date_types_when_saved_then_sorted_and_iso_serialized(state):
    # Regression: a delta run used to mix archive records (ISO strings) with fresh
    # Plaid records (datetime objects) in one store — sorting must not TypeError,
    # and date/datetime values must land as ISO ('T'-separated) strings.
    store = {
        "t_old": {"transaction_id": "t_old", "date": "2026-01-02", "amount": 5.0},
        "t_new": {"transaction_id": "t_new", "date": datetime.date(2026, 1, 1),
                  "datetime": datetime.datetime(2026, 1, 1, 12, 30), "amount": 9.0},
    }
    save_raw_store(store)
    loaded = load_raw_store()
    assert loaded["t_new"]["date"] == "2026-01-01"
    assert loaded["t_new"]["datetime"] == "2026-01-01T12:30:00"  # isoformat, not str()
    assert loaded["t_old"] == store["t_old"]


def given_missing_credentials_when_get_client_then_systemexit(monkeypatch):
    monkeypatch.delenv("PLAID_CLIENT_ID", raising=False)
    monkeypatch.setenv("PLAID_SECRET", "secret")
    with pytest.raises(SystemExit):
        get_client()


def given_invalid_env_when_get_client_then_systemexit(monkeypatch):
    monkeypatch.setenv("PLAID_CLIENT_ID", "id")
    monkeypatch.setenv("PLAID_SECRET", "secret")
    monkeypatch.setenv("PLAID_ENV", "staging")  # not production/sandbox
    with pytest.raises(SystemExit):
        get_client()


def given_valid_env_when_get_client_then_returns_plaid_api(monkeypatch):
    monkeypatch.setenv("PLAID_CLIENT_ID", "id")
    monkeypatch.setenv("PLAID_SECRET", "secret")
    monkeypatch.setenv("PLAID_ENV", "sandbox")
    client = get_client()
    assert isinstance(client, plaid_api.PlaidApi)
