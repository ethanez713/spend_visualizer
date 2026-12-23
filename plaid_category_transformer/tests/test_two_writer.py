"""End-to-end two-writer scenarios over a shared (in-memory) Drive.

Two "machines" — a scheduled server (rules-only, ``--llm-defer``) and a desktop
LLM box — each with their own store, worklist, and intent log, share one fake
Drive head. Every scenario drives the REAL ``run()`` path on both sides
(adopt → audit → replay → push) and asserts the no-data-loss properties the
adopt design exists for: local-ahead work survives, deferred rows get their LLM
pass exactly once, and human corrections cross machines without being reverted.
Everything stays offline; "Drive" is a dict.
"""
import json
from pathlib import Path

import pytest

import persister
import src.transformer as tr
from src import drive
from src.incremental import HASH_PENDING_LLM, SOURCE_HASH_FIELD
from src.manual import append_intent, build_intent, load_intents


class StubLLM:
    """CategoryLLM stand-in: runs 'successfully' and flags nothing."""

    def __init__(self, ran_ok: bool = True):
        self._outcome = ran_ok
        self.ran_ok = False

    def categorize(self, items):
        self.ran_ok = self._outcome
        return {}


class SharedDrive:
    files: dict = {}


class FakeDriveSync:
    """DriveSync stand-in backed by the shared dict — one 'Drive' for all machines."""

    def __init__(self, file_name, folder_name="transactions_archive", secrets_dir=None):
        self.file_name = file_name

    def pull(self):
        return SharedDrive.files.get(self.file_name)

    def push(self, local_path, mime="application/x-ndjson"):
        SharedDrive.files[self.file_name] = Path(local_path).read_bytes()
        return f"https://drive.example/{self.file_name}"


@pytest.fixture(autouse=True)
def shared_drive(monkeypatch):
    SharedDrive.files = {}
    monkeypatch.setattr(persister, "DriveSync", FakeDriveSync)


class Machine:
    """One writer: its own data dir (store, worklist, intent log) + the shared Drive."""

    def __init__(self, root: Path, name: str):
        d = root / name
        d.mkdir()
        self.input = str(d / "input.jsonl")
        self.out_jsonl = str(d / "categorized.jsonl")
        self.out_csv = str(d / "categorized.csv")
        self.flags_csv = str(d / "flags.csv")
        self.log = str(d / "log.jsonl")
        self.edits = str(d / "manual_edits.jsonl")
        self.conflicts = str(d / "adopt_conflicts.jsonl")

    def write_input(self, store: dict) -> None:
        Path(self.input).write_text(
            "\n".join(json.dumps(r) for r in store.values()) + "\n")

    def run(self, monkeypatch, *, llm=None, defer=False, drive=True) -> dict:
        monkeypatch.setattr(tr, "CategoryLLM", lambda debug=False: llm)
        tr.run(input_path=self.input, out_jsonl=self.out_jsonl, out_csv=self.out_csv,
               flags_csv=self.flags_csv, log_path=self.log,
               levels={"LOW", "MEDIUM", "HIGH", "VERY_HIGH", "UNKNOWN"},
               memory_path=None, do_drive=drive,
               no_llm=(llm is None and not defer), defer_llm=defer,
               debug=False, edits_path=self.edits)
        return persister.load_jsonl(self.out_jsonl)


def _head() -> dict:
    return persister.load_jsonl_bytes(SharedDrive.files.get(drive.DRIVE_JSONL_NAME))


@pytest.fixture
def machines(tmp_path, make_record):
    server, desktop = Machine(tmp_path, "server"), Machine(tmp_path, "desktop")
    raw = {"txn_1": make_record()}          # both fetched the same raw store
    server.write_input(raw)
    desktop.write_input(raw)
    return server, desktop


def given_server_deferred_rows_when_desktop_audits_then_server_adopts(
        machines, monkeypatch):
    # The steady-state split: server defers the LLM nightly; the desktop run picks
    # the pending rows up exactly once; the server's next night adopts the result
    # instead of clobbering it back to pending.
    server, desktop = machines

    server.run(monkeypatch, defer=True)
    assert _head()["txn_1"][SOURCE_HASH_FIELD] == HASH_PENDING_LLM

    desktop.run(monkeypatch, llm=StubLLM(ran_ok=True))
    server_store = server.run(monkeypatch, defer=True)

    assert server_store["txn_1"][SOURCE_HASH_FIELD] != HASH_PENDING_LLM
    assert _head()["txn_1"][SOURCE_HASH_FIELD] != HASH_PENDING_LLM


def given_local_store_ahead_of_head_when_drive_run_then_local_work_survives(
        machines, monkeypatch):
    # THE no-data-loss case: the desktop audited offline (or its push failed), so
    # its local store is AHEAD of the Drive head. The next Drive run must keep the
    # newer local work — and log both versions of the conflict it resolved.
    server, desktop = machines

    server.run(monkeypatch, defer=True)                          # head: pending
    desktop.run(monkeypatch, llm=StubLLM(ran_ok=True), drive=False)  # newer, unpushed
    desktop_store = desktop.run(monkeypatch, llm=StubLLM(ran_ok=True))

    assert desktop_store["txn_1"][SOURCE_HASH_FIELD] != HASH_PENDING_LLM
    assert _head()["txn_1"][SOURCE_HASH_FIELD] != HASH_PENDING_LLM

    entry = json.loads(Path(desktop.conflicts).read_text().splitlines()[0])
    assert entry["kept"] == "local"                  # the resolver chose our work
    assert entry["remote"][SOURCE_HASH_FIELD] == HASH_PENDING_LLM  # loser kept too


def given_stale_machine_when_drive_run_then_head_cannot_shrink(
        machines, monkeypatch, make_record):
    # "Always appending", end to end: a machine whose raw input is missing POSTED
    # rows (stale fetch, truncated store) must stop rather than push a shrunken
    # head. Settled pendings remain the only legitimate shrinkage (prune gate).
    server, desktop = machines
    raw = {"txn_1": make_record(),
           "txn_2": make_record(transaction_id="txn_2")}
    server.write_input(raw)
    server.run(monkeypatch, defer=True)               # head: 2 posted rows
    desktop.write_input({"txn_1": make_record()})     # stale: missing txn_2

    with pytest.raises(SystemExit) as exc:
        desktop.run(monkeypatch, llm=StubLLM(ran_ok=True))

    assert "prune gate" in str(exc.value)
    assert set(_head()) == {"txn_1", "txn_2"}         # head untouched


def given_server_correction_and_desktop_audit_then_both_survive_the_cycle(
        machines, monkeypatch):
    # A human correction captured on the server (its intent log only) and a
    # desktop LLM pass must BOTH survive a full server → desktop → server cycle:
    # the intent log union-merge prevents the stale desktop log from reverting
    # the correction, and the LLM result isn't clobbered back to pending.
    server, desktop = machines
    target = ("ENTERTAINMENT", "ENTERTAINMENT_MUSIC_AND_AUDIO")
    Path(server.edits).write_text(json.dumps({
        "id": "ui-1", "action": "edit", "scope": "transaction",
        "match": {"transaction_id": "txn_1"},
        "set": {"primary": target[0], "detailed": target[1]}}) + "\n")

    server.run(monkeypatch, defer=True)                    # correction + log pushed
    desktop_store = desktop.run(monkeypatch, llm=StubLLM(ran_ok=True))
    server_store = server.run(monkeypatch, defer=True)

    for store in (desktop_store, server_store, _head()):
        pfc = store["txn_1"]["personal_finance_category"]
        assert (pfc["primary"], pfc["detailed"]) == target
        assert store["txn_1"]["category_update_step"] == "manual"
    assert server_store["txn_1"][SOURCE_HASH_FIELD] != HASH_PENDING_LLM
    # The desktop's log adopted the server's intent — the anti-revert guarantee.
    assert json.loads(Path(desktop.edits).read_text().splitlines()[0])["id"] == "ui-1"


def _correction(make_record) -> dict:
    return build_intent(scope="transaction", primary="FOOD_AND_DRINK",
                        detailed="FOOD_AND_DRINK_COFFEE", record=make_record())


def given_torn_line_in_the_shared_log_when_either_machine_runs_then_good_intents_apply(
        machines, monkeypatch, make_record, capsys):
    server, desktop = machines
    torn = json.dumps(_correction(make_record))[:40]
    good = json.dumps({**_correction(make_record), "note": "line\u2028separator"},
                      ensure_ascii=False)
    SharedDrive.files["manual_edits.jsonl"] = f"{torn}\n{good}\n[]\n".encode()

    for machine in (server, desktop):
        store = machine.run(monkeypatch)
        assert store["txn_1"]["category_update_step"] == "manual"
    assert "skipping corrupt line 1 in the Drive copy" in capsys.readouterr().err


def given_interrupted_append_when_next_intent_is_added_then_it_is_not_lost(tmp_path, make_record):
    log = tmp_path / "manual_edits.jsonl"
    append_intent(str(log), _correction(make_record))
    log.write_bytes(log.read_bytes() + b'{"id": "half')

    added = append_intent(str(log), _correction(make_record))

    assert load_intents(str(log))[-1] == added
    assert len(load_intents(str(log))) == 2


def given_no_data_directory_when_restoring_from_drive_then_the_log_is_created(
        machines, monkeypatch, make_record, tmp_path):
    server, desktop = machines
    append_intent(server.edits, _correction(make_record))
    server.run(monkeypatch)
    desktop.edits = str(tmp_path / "fresh" / "data" / "manual_edits.jsonl")

    store = desktop.run(monkeypatch)

    assert store["txn_1"]["category_update_step"] == "manual"


@pytest.mark.parametrize("failing", ["manual_edits.jsonl", drive.DRIVE_JSONL_NAME])
def given_an_upload_fails_when_run_then_exits_nonzero_and_no_correction_is_undone(
        machines, monkeypatch, make_record, failing):
    server, desktop = machines
    append_intent(server.edits, _correction(make_record))

    class FailingDrive(FakeDriveSync):
        def push(self, local_path, mime="application/x-ndjson"):
            return None if self.file_name == failing else super().push(local_path, mime)

    with monkeypatch.context() as broken:
        broken.setattr(persister, "DriveSync", FailingDrive)
        with pytest.raises(SystemExit, match=failing):
            server.run(broken)
    desktop.run(monkeypatch)
    store = server.run(monkeypatch)

    assert store["txn_1"]["category_update_step"] == "manual"
    assert _head()["txn_1"]["category_update_step"] == "manual"
