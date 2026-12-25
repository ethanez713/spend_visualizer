"""The Drive copy of the categorized store and the intent log: adopting it before a run, and
pushing back after. ``DriveSync`` is imported where it is used, so an offline run never loads
the Google client."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime

import persister

from . import issues
from .manual import load_intents, parse_intents
from .paths import SECRETS_DIR
from .private_files import open_private

DRIVE_FOLDER = "transactions_archive"
DRIVE_JSONL_NAME = "transactions_categorized.jsonl"
DRIVE_EDITS_NAME = "manual_edits.jsonl"


def _adopt_remote_edits(edits_path: str, secrets_dir: str = SECRETS_DIR) -> None:
    """Union-merge the Drive copy of the manual-edits intent log into the local one.

    Replay reverts any manually-corrected row whose covering intent is missing from
    the LOCAL log (``apply_manual_edits``) — so a machine replaying a stale log would
    silently undo corrections made on the other machine. Adopting the remote log
    first closes that hole: remote entries keep their order (the trunk), local
    entries the remote lacks (by intent ``id``) are re-appended after, preserving
    local order — a rebase. Revoke tombstones merge like any entry; entries without
    an id are kept. The union is what this run replays and pushes, so both
    machines' logs converge.
    """
    from persister import DrivePullError, DriveSync
    try:
        raw = DriveSync(DRIVE_EDITS_NAME, folder_name=DRIVE_FOLDER,
                        secrets_dir=secrets_dir).pull()
    except DrivePullError as e:
        sys.exit(
            f"  drive head: STOP — could not read the remote intent log ({e}). "
            "Replaying a possibly-stale local log could revert the other machine's "
            "corrections. Retry when Drive is reachable, or run --no-drive to stay "
            "local."
        )
    if not raw:
        return
    remote_entries = parse_intents(raw, "the Drive copy of the intent log")
    local_entries = load_intents(edits_path)
    remote_ids = {e.get("id") for e in remote_entries if e.get("id")}
    merged = remote_entries + [e for e in local_entries
                               if not e.get("id") or e["id"] not in remote_ids]
    if merged == local_entries:
        return
    os.makedirs(os.path.dirname(os.path.abspath(edits_path)), exist_ok=True)
    tmp = edits_path + ".tmp"
    with open_private(tmp) as f:
        for entry in merged:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp, edits_path)
    print(f"  drive head: adopted {len(merged) - len(local_entries)} remote intent "
          f"entr{'y' if len(merged) - len(local_entries) == 1 else 'ies'} "
          f"into {edits_path}")


def conflict_log_path(out_jsonl: str) -> str:
    """The adopt-conflict audit log lives next to the categorized store — in the
    data root and OUTSIDE any logs/ dir (logs/ is gitignored; this file must ride
    the data repo's daily git push so losing versions are durable off-machine)."""
    return os.path.join(os.path.dirname(os.path.abspath(out_jsonl)),
                        "adopt_conflicts.jsonl")


def _newer_audit_wins(local_rec: dict, remote_rec: dict) -> dict:
    """Conflict policy: the side whose audit content changed more recently wins.

    ``category_audited_at`` is stamped only when audit content actually changes
    (see ``schema.stamp_audited_at``), so "newer stamp" means "newer real work" —
    a local store that is ahead of the Drive head (offline review session, crash
    between save and push, lost push race) keeps its work. Missing stamps sort
    oldest; a tie keeps the REMOTE value (pre-stamp rows: the old behavior).
    ISO-8601 UTC strings compare correctly as strings.
    """
    local_t = local_rec.get("category_audited_at") or ""
    remote_t = remote_rec.get("category_audited_at") or ""
    return local_rec if local_t > remote_t else remote_rec


def _log_adopt_conflicts(conflict_log: str | None, report, prior: dict,
                         remote: dict) -> None:
    """Append BOTH versions of every conflict to a JSONL audit log (data root).

    Nothing is ever silently discarded: even when the resolver picks wrong, the
    losing record's full content is recoverable here — and the data repo's daily
    git push makes the log durable off-machine.
    """
    if not conflict_log or not report.conflicts:
        return
    now = datetime.now().isoformat(timespec="seconds")
    with open_private(conflict_log, "a") as f:
        for tid in report.conflicts:
            f.write(json.dumps({
                "ts": now,
                "transaction_id": tid,
                "kept": "local" if report.merged[tid] is prior[tid] else "remote",
                "local": prior[tid],
                "remote": remote[tid],
            }, ensure_ascii=False) + "\n")
    issues.report(f"Your two computers had categorized {len(report.conflicts)} transaction(s) "
                  f"differently. The newer audit was kept; both versions are in {conflict_log}.")


def _with_newest_claude_stamps(merged: dict[str, dict], remote: dict[str, dict]) -> dict:
    """``claude_audited_at`` is metadata, so a row differing only in it keeps its local copy
    and would push the other machine's stamp off the Drive head."""
    out = dict(merged)
    for tid in merged.keys() & remote.keys():
        stamp = remote[tid].get("claude_audited_at") or ""
        if stamp > (merged[tid].get("claude_audited_at") or ""):
            out[tid] = {**merged[tid], "claude_audited_at": stamp}
    return out


def adopt_drive_head(prior: dict[str, dict], *, edits_path: str | None = None,
                     force_push: bool = False, conflict_log: str | None = None,
                     secrets_dir: str = SECRETS_DIR) -> dict[str, dict]:
    """Rebase this machine onto the Drive head before any audit or write.

    The categorized store has TWO legitimate writers — a scheduled server run and
    occasional desktop Claude audit/review runs — serialized through the Drive copy:
    every Drive-enabled run STARTS by adopting the remote head and ENDS by pushing the
    full local store. Adoption is ``persister.reconcile``'s preserved union:

    - remote-only rows are taken (the other machine audited them; also restores a
      lost/reset local store from Drive),
    - conflicts are resolved by ``_newer_audit_wins`` — the more recently audited
      side keeps its work, whichever machine it came from; BOTH versions are
      appended to ``conflict_log`` first, so no version is ever silently lost,
    - local-only rows are kept (work not yet pushed survives).

    The manual-edits intent log is adopted first (see ``_adopt_remote_edits``) —
    store and log must move together or replay reverts the other machine's
    corrections.

    A pull FAILURE still stops the run: pushing blind over an unreadable remote
    could clobber the other writer. ``--force-push`` skips adoption entirely — the
    human has declared the LOCAL store (and log) authoritative; it bypasses a pull
    failure the same way. External tamper of the Drive copy, which the old
    stop-on-divergence gate existed to catch, is now adopted rather than stopped:
    with a second writer, "remote is ahead" is routine, and tamper forensics moved
    to the append-only Drive revisions and the data repo's git history.
    """
    from persister import DrivePullError, DriveSync
    if force_push:
        print("  drive head: --force-push — skipping adoption; the LOCAL store is "
              "authoritative and the Drive copy will be overwritten (as a new "
              "revision; history survives).", file=sys.stderr)
        return prior
    try:
        remote = persister.load_jsonl_bytes(
            DriveSync(DRIVE_JSONL_NAME, folder_name=DRIVE_FOLDER,
                      secrets_dir=secrets_dir).pull())
    except DrivePullError as e:
        sys.exit(
            f"  drive head: STOP — could not read the Drive remote ({e}), so the "
            "other machine's work cannot be adopted and the end-of-run push might "
            "clobber it. Nothing was audited or written. Retry when Drive is "
            "reachable, run --no-drive to stay local, or --force-push to declare "
            "the local store authoritative."
        )
    if edits_path is not None:
        _adopt_remote_edits(edits_path, secrets_dir)
    if not remote:
        return prior
    # txn_owner is collector metadata; category_audited_at is the resolver's recency
    # signal — neither is audit content, so neither may READ as a conflict (rows equal
    # modulo these fields stay in_sync, local copy kept).
    report = persister.reconcile(
        prior, remote,
        metadata_fields=("txn_owner", "category_audited_at", "claude_audited_at"),
        conflict_resolver=_newer_audit_wins)
    if not report.conflicts and not report.remote_only:
        return _with_newest_claude_stamps(report.merged, remote)
    _log_adopt_conflicts(conflict_log, report, prior, remote)
    kept_local = sum(1 for k in report.conflicts if report.merged[k] is prior[k])
    print(f"  drive head: adopting remote work — {len(report.remote_only)} "
          f"remote-only row(s) taken, {len(report.conflicts)} conflict(s) resolved "
          f"by newest audit stamp ({kept_local} kept local, "
          f"{len(report.conflicts) - kept_local} took remote), "
          f"{len(report.local_only)} local-only row(s) kept.")
    return _with_newest_claude_stamps(report.merged, remote)


def push_outputs(out_jsonl: str, out_csv: str, flags_csv: str,
                        edits_path: str | None = None) -> None:
    """Push the output files to Drive as new revisions (shared by run/review).

    The intent log goes first, and a failure stops there: the other machine reverts a
    corrected row whose intent it cannot see, so the store must never arrive ahead of the
    log. Any failed upload exits non-zero; the local files are already saved.
    """
    print("  ⚠ Drive sync ON — the categorized store will leave this machine "
          "(Google Drive). Use --no-drive to keep it local.")
    from persister import DriveSync
    jsonl, csv = "application/x-ndjson", "text/csv"
    uploads = [(DRIVE_JSONL_NAME, out_jsonl, jsonl),
               ("transactions_categorized.csv", out_csv, csv),
               ("flagged_for_review.csv", flags_csv, csv)]
    if edits_path and os.path.isfile(edits_path):
        uploads.insert(0, (DRIVE_EDITS_NAME, edits_path, jsonl))
    for name, path, mime in uploads:
        link = DriveSync(name, folder_name=DRIVE_FOLDER,
                         secrets_dir=SECRETS_DIR).push(path, mime=mime)
        if not link:
            sys.exit(f"  Drive: STOP — uploading {name} failed (reason above), so it and "
                     "anything after it were not pushed. The local files are saved; the next "
                     "Drive-enabled run pushes them. Without a Drive setup, use --no-drive.")
        print(f"  Drive: pushed {name} → {link}")
