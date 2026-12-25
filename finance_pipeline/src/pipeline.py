"""End-to-end finance pipeline: fetch → categorize → analyze.

Runs the three sibling components in sequence, each as a subprocess under its own
venv from its own repo root, stopping at the first non-zero exit:

  1. ``transactions``  — /transactions/sync pulls everything new since the last run
     (cursor-based), reconciles the raw store against the Drive remote with Plaid as
     the golden repair source, updates its durable store in ``data/``,
     and pushes new Drive revisions of the raw JSONL + CSV. Conflicts the golden
     re-fetch cannot resolve exit non-zero → the pipeline STOPS before persisting.
  2. ``plaid_category_transformer`` — audits the new/changed rows (mechanical rules
    , plus the local LLM under ``--llm``), updates ``data/transactions_categorized.{jsonl,csv}`` and
     the review worklist, and pushes Drive revisions. It adopts the Drive head first
     and exits non-zero (pipeline STOPS) if that head cannot be read.
  2b. (optional) the external ``converter`` project — only when one is configured
     (see ``config._converter_dir``). Regenerates the budget ledger CSV the Budget
     tab reads so its categories match the established budget. Local-only and
     NON-fatal: it derives a view, never touches the source stores.
  2d. (``--sheet-sync``, on by default when a converter is configured; ``--no-drive``
     skips it) sheet sync, INSIDE the lock after the ledger regen and before the
     data push, so the intents it appends land in this run's commit. Three
     subprocesses, in order: converter ``mine_edits.py``, analyzer
     ``python -m tools.sheet_sync``, converter ``push_edits.py``. NON-fatal: a
     non-zero substep warns and the rest of 2d is skipped; the run continues.
  2c. (``--sheet``, on by default when a converter is configured, off under
     ``--no-drive``) the converter again, in its incremental Sheet mode: it uploads a new Google Sheet with
     the settled rows earlier Sheets don't hold yet (plus warning rows for pending
     rows an earlier Sheet holds that changed) — the converter's ``sheet_state``
     owns that bookkeeping. NON-fatal; the Sheet URL is captured via the converter's
     ``--url-file`` (absent when nothing was new) and opened as an extra browser tab,
     along with any URLs pinned in ``<data_root>/pinned_tabs`` (e.g. the master
     budget spreadsheet). Runs OUTSIDE the lock, after the data push.
  2e. (same ``--sheet-sync`` switch; still runs under ``--no-drive``, since it is
     local) master cross-check, OUTSIDE the lock, after the incremental Sheet
     step. Analyzer ``tools/export_budget_rows.py``, then this repo's
     ``tools/sheet_compare.py --three-way``. NON-fatal.
  3. ``spend_analyzer`` — serves the Streamlit UI over the categorized store and
     opens the default browser at the local URL.

The components own all domain logic (sync cursors, reconcile policy, audit rules,
review flow, Drive sync). This orchestrator is deliberately just preflight +
choreography, and needs only the Python standard library.
"""
from __future__ import annotations

import argparse
import fcntl
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path

from . import issues
from .config import Config, default_config
from .git_push import push_data

# Files that let persister's DriveSync authenticate; copied (locally) from
# transactions/.secrets into the transformer's .secrets on first Drive-enabled run.
_DRIVE_CRED_FILES = ("client_secret.json", "token.json")

# This file is <repo>/finance_pipeline/src/pipeline.py. The master cross-check
# runs this repo's tools/sheet_compare.py with the pipeline's own interpreter.
_PIPELINE_DIR = Path(__file__).resolve().parents[1]


def parse_args(argv=None, *, default_port: int = 8501) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="finance_pipeline",
        description="Fetch new Plaid transactions, audit/correct their categories, "
                    "persist raw + categorized stores to Google Drive, then launch "
                    "the Spend Analyzer UI in the default browser.",
    )
    p.add_argument("--no-drive", action="store_true",
                   help="keep everything off Google: no Drive pull/reconcile/push in any "
                        "component, no Sheet sync, and no Sheet upload unless --sheet asks "
                        "for it (Plaid is still fetched; --no-push-data keeps the data repo "
                        "local too)")
    llm_group = p.add_mutually_exclusive_group()
    llm_group.add_argument("--llm", action="store_true",
                           help="enable the transformer's local-LLM review stage (OFF by "
                                "default since the 7B was too noisy; the Claude ritual is "
                                "the default reviewer — see plaid_category_transformer)")
    llm_group.add_argument("--no-llm", action="store_true",
                           help="explicitly skip the transformer's local-LLM stage (the "
                                "default now; rules still apply, rows stamp as fully audited)")
    llm_group.add_argument("--llm-defer", action="store_true",
                           help="rules-only categorize now, rows stay pending so a later "
                                "--llm run audits them")
    p.add_argument("--force-push", action="store_true",
                   help="pass through to the transformer: skip adopting the Drive head "
                        "and treat the local categorized store as authoritative")
    p.add_argument("--push-data", action=argparse.BooleanOptionalAction, default=True,
                   help="after the data steps succeed, commit the data-root git repo "
                        "(if dirty) and push it to its 'origin' remote (default: on; "
                        "--no-push-data on any machine that isn't the data repo's "
                        "sole pusher)")
    p.add_argument("--no-convert", action="store_true",
                   help="skip regenerating the external budget ledger even if a "
                        "converter is configured (see the README's converter step)")
    p.add_argument("--sheet", action=argparse.BooleanOptionalAction, default=None,
                   help="after the data steps, run the external converter's incremental "
                        "Google-Sheet upload (everything not yet exported) and open the "
                        "new Sheet (plus any URLs in "
                        "<data_root>/pinned_tabs) as extra browser tabs (default: on "
                        "when a converter is configured, except under --no-drive; an "
                        "explicit --sheet without one fails preflight)")
    p.add_argument("--sheet-sync", action=argparse.BooleanOptionalAction, default=None,
                   help="turn manual plaid-Sheet edits into budget edits and write the "
                        "analyzer's budget edits into the Sheets (inside the lock, before "
                        "the data push), then cross-check the "
                        "master workbook afterwards (default: on when a converter is "
                        "configured; --no-sheet-sync skips both; --no-drive skips the "
                        "Drive-writing sync but still cross-checks locally; an explicit "
                        "--sheet-sync without a converter fails preflight)")
    p.add_argument("--no-ui", action="store_true",
                   help="stop after the data steps; don't launch the Streamlit UI")
    p.add_argument("--no-browser", action="store_true",
                   help="launch the UI but don't open a browser window")
    p.add_argument("--port", type=int, default=default_port,
                   help=f"Streamlit port (default {default_port})")
    return p.parse_args(argv)


def fetch_cmd(cfg: Config, args: argparse.Namespace) -> list[str]:
    cmd = [str(cfg.transactions_python), "fetch_transactions.py"]
    if args.no_drive:
        cmd.append("--no-drive")
    return cmd


def categorize_cmd(cfg: Config, args: argparse.Namespace) -> list[str]:
    cmd = [str(cfg.transformer_python), "categorize.py"]
    if args.no_drive:
        cmd.append("--no-drive")
    if args.llm:
        cmd.append("--llm")
    if args.no_llm:
        cmd.append("--no-llm")
    if args.llm_defer:
        cmd.append("--llm-defer")
    if args.force_push:
        cmd.append("--force-push")
    return cmd


def convert_cmd(cfg: Config) -> list[str]:
    """Regenerate the budget ledger from the just-categorized store, fully local.

    ``--all`` converts the whole history so the Budget tab's trailing averages have
    every month, and ``--no-upload`` keeps it offline (no Google-Sheet egress —
    the month-Sheet upload is a separate step). The converter never fetches: this
    pipeline is its upstream (invocation is one-directional, pipeline → converter)."""
    return [str(cfg.converter_python), "refresh.py", "--all",
            "--no-upload", "--output", str(cfg.budget_ledger_csv)]


def sheet_cmd(cfg: Config, url_file: str) -> list[str]:
    """The converter's incremental Sheet mode: upload everything earlier Sheets don't
    hold as a new Google Sheet, reporting the Sheet's URL through ``url_file`` so the
    pipeline can open it in a browser tab."""
    return [str(cfg.converter_python), "refresh.py", "--url-file", url_file]


def _converter_ready(cfg: Config) -> bool:
    return cfg.converter_python is not None and cfg.converter_python.is_file()


def _sheet_sync_active(cfg: Config, args: argparse.Namespace) -> bool:
    """Both sheet-sync steps were requested and a converter is configured."""
    return bool(args.sheet_sync) and cfg.converter_dir is not None


def _sync_sheet_will_run(cfg: Config, args: argparse.Namespace) -> bool:
    """2d reads and writes Google Drive, so --no-drive skips it. 2e still runs."""
    return _sheet_sync_active(cfg, args) and not args.no_drive


def ui_cmd(cfg: Config, args: argparse.Namespace) -> list[str]:
    return [str(cfg.analyzer_streamlit), "run", "app.py",
            "--server.port", str(args.port)]


def ensure_drive_creds(cfg: Config) -> None:
    """Seed the transformer's .secrets with Drive credentials if it has none.

    Each Drive-pushing component keeps its own ``.secrets`` (credentials AND its own
    ``drive_state.json`` file-id memory) — persister is a pure library and holds no
    state of its own. The original OAuth'd credentials live in
    ``transactions/.secrets``; copy them over — locally, owner-only — so the
    transformer's first Drive push doesn't silently degrade to "no client_secret.json
    found".
    """
    if (cfg.transformer_secrets / "client_secret.json").is_file():
        return
    if not (cfg.transactions_secrets / "client_secret.json").is_file():
        sys.exit(
            "✖ Drive sync is enabled but no Google credentials exist at "
            f"{cfg.transactions_secrets}/client_secret.json.\n"
            "  Either set up Drive access (see persister/README.md for the OAuth "
            "steps) or run with --no-drive for a fully local run."
        )
    cfg.transformer_secrets.mkdir(mode=0o700, exist_ok=True)
    cfg.transformer_secrets.chmod(0o700)
    copied = []
    for name in _DRIVE_CRED_FILES:
        src = cfg.transactions_secrets / name
        if src.is_file():
            dst = cfg.transformer_secrets / name
            shutil.copy2(src, dst)
            dst.chmod(0o600)
            copied.append(name)
    print(f"  preflight: seeded {cfg.transformer_secrets} with {', '.join(copied)} "
          "from transactions/.secrets (local copy, 0600)")


def _ollama_reachable(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def preflight(cfg: Config, args: argparse.Namespace) -> None:
    """Fail fast, with one combined report, on anything that would break mid-run."""
    problems = []
    for what, path in (
        ("transactions repo", cfg.transactions_dir),
        ("plaid_category_transformer repo", cfg.transformer_dir),
        ("spend_analyzer repo", cfg.analyzer_dir),
        ("transactions venv python", cfg.transactions_python),
        ("transformer venv python", cfg.transformer_python),
        ("analyzer venv streamlit", cfg.analyzer_streamlit),
    ):
        if not path.exists():
            problems.append(f"  - {what} missing: {path}")
    tokens = cfg.transactions_dir / ".secrets" / "tokens.json"
    if not tokens.is_file():
        problems.append(
            f"  - no linked banks ({tokens} missing): run "
            f"`{cfg.transactions_python} app.py` in {cfg.transactions_dir} "
            "and link your banks first"
        )
    # Only an explicit flag gets here without a working converter: main() turns the
    # defaults off for one, so an optional step never stops the run.
    for flag, enabled in (("--sheet", args.sheet), ("--sheet-sync", args.sheet_sync)):
        if not enabled:
            continue
        if not cfg.converter_dir:
            problems.append(
                f"  - {flag} needs a configured converter: set "
                "$SPEND_VISUALIZER_CONVERTER or <data_root>/converter_root"
            )
        elif cfg.converter_python is None or not cfg.converter_python.is_file():
            problems.append(
                f"  - {flag}: converter venv python missing ({cfg.converter_python}); "
                "rebuild the converter's .venv"
            )
    if problems:
        sys.exit("✖ Preflight failed:\n" + "\n".join(problems))

    if not args.no_drive:
        ensure_drive_creds(cfg)
    # The local LLM is OFF by default now, so only warn about Ollama when it was asked for.
    if args.llm and not _ollama_reachable(cfg.ollama_port):
        print(f"  ⚠ --llm was requested but Ollama is not reachable on "
              f"127.0.0.1:{cfg.ollama_port} — the transformer will skip its LLM review "
              "stage (mechanical rules still apply). Start it with `ollama serve`.")


@contextmanager
def pipeline_lock(data_root):
    """Hold an exclusive flock for the data steps so a timer-scheduled run and a
    manual one can't interleave writes on the same machine (cross-machine
    concurrency is already handled by the components' Drive reconcile). Held for
    fetch → categorize → ledger regen → sheet sync → push only. Released before
    the incremental Sheet upload, the master cross-check, and the UI: the UI
    runs indefinitely and is read-only, and a slow Google API must not keep the
    next day's run out. The lock file is never deleted (unlinking would race
    another process opening it)."""
    data_root.mkdir(parents=True, exist_ok=True)
    lock_path = data_root / ".pipeline.lock"
    with lock_path.open("w") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(f"✖ Another pipeline run holds {lock_path} — a scheduled or "
                     "manual run is in progress; re-run when it finishes.")
        yield


def run_step(name: str, cmd: list[str], cwd) -> None:
    """Run one component to completion, streaming its output; stop on failure."""
    print(f"\n━━━ {name} ━━━")
    t0 = time.monotonic()
    rc = subprocess.run(cmd, cwd=cwd).returncode
    if rc != 0:
        sys.exit(f"\n✖ Pipeline stopped: {name} exited with code {rc}. "
                 "Fix/inspect above, then re-run.")
    print(f"✓ {name} finished in {time.monotonic() - t0:.0f}s")


def convert_ledger(cfg: Config, args: argparse.Namespace) -> None:
    """Optionally regenerate the external budget ledger from the categorized store.

    No-op unless a converter is configured (`cfg.converter_dir`) and `--no-convert`
    wasn't passed. Unlike the data steps, this is NON-fatal: it only derives a view
    over already-persisted data (it never touches the source stores), so a converter
    hiccup must not sink the core pipeline or the UI — it warns loudly and continues."""
    if args.no_convert or not cfg.converter_dir:
        return
    print("\n━━━ convert (external budget ledger) ━━━")
    if cfg.converter_python is None or not cfg.converter_python.is_file():
        _warn_skip("convert", f"converter configured at {cfg.converter_dir} but its venv python "
                   f"is missing ({cfg.converter_python}); skipping ledger regen. "
                   "Rebuild the converter's .venv, or unset its pointer.")
        return
    t0 = time.monotonic()
    rc = subprocess.run(convert_cmd(cfg), cwd=cfg.converter_dir).returncode
    if rc != 0:
        _warn_skip("convert", f"converter exited {rc}; the Budget tab will use the previous "
                   "ledger (or its built-in categorization).")
        return
    print(f"✓ convert finished in {time.monotonic() - t0:.0f}s → {cfg.budget_ledger_csv}")


def upload_sheet(cfg: Config) -> str | None:
    """(--sheet) Upload what earlier Sheets don't hold as a new Google Sheet via the
    converter.

    Runs AFTER the lock is released — it's read-only over the categorized store, and
    a slow Google API must not keep the next scheduled run out. NON-fatal like the
    ledger regen: a failed upload just means no Sheet tab to open. Returns the new
    Sheet's URL (read back through the converter's --url-file), or None."""
    print("\n━━━ sheet (incremental Google-Sheet upload) ━━━")
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        url_file = Path(tmp) / "sheet_url.txt"
        rc = subprocess.run(sheet_cmd(cfg, str(url_file)),
                            cwd=cfg.converter_dir).returncode
        if rc != 0:
            _warn_skip("sheet", f"sheet upload exited {rc}; no Sheet tab will be opened. "
                       "Re-run refresh.py in the converter to retry the upload alone.")
            return None
        if not url_file.is_file():
            print("  ⚠ converter succeeded but reported no Sheet URL (nothing new to "
                  "export, or the upload skipped/failed inside the converter) — no "
                  "Sheet tab to open.")
            return None
        url = url_file.read_text(encoding="utf-8").strip()
    print(f"✓ sheet finished in {time.monotonic() - t0:.0f}s → {url}")
    return url


def _warn_skip(step: str, detail: str) -> None:
    print(f"  ⚠ {step}: {detail} Core pipeline unaffected.")
    issues.add(f"{step}: {detail}")


def sync_sheet(cfg: Config, args: argparse.Namespace) -> None:
    """Turn manual plaid-Sheet edits into budget-edit intents, and the household's
    analyzer edits into Sheet writes.

    Inside the lock, after the ledger regen and before the data push, so the
    intents these tools append are in this run's commit. ``--no-drive`` skips
    it (the tools read and write Google Drive). NON-fatal: a non-zero substep
    skips the rest of this step — a later tool would act on a partial mine —
    and the run continues."""
    if not _sync_sheet_will_run(cfg, args):
        return
    print("\n━━━ sheet sync ━━━")
    # (label, interpreter, argv, cwd). Order is the contract: mine, apply, push.
    steps = (
        ("mine_edits.py", cfg.converter_python, ["mine_edits.py"], cfg.converter_dir),
        ("tools.sheet_sync", cfg.analyzer_python,
         ["-m", "tools.sheet_sync"], cfg.analyzer_dir),
        ("push_edits.py", cfg.converter_python, ["push_edits.py"], cfg.converter_dir),
    )
    t0 = time.monotonic()
    for label, py, argv, cwd in steps:
        if py is None or not Path(py).is_file():
            _warn_skip("sheet sync",
                       f"{label} interpreter missing ({py}); skipping the rest "
                       "of sheet sync this run.")
            return
        rc = subprocess.run([str(py), *argv], cwd=cwd).returncode
        if rc != 0:
            _warn_skip("sheet sync",
                       f"{label} exited {rc}; skipping the rest of sheet sync this run.")
            return
    print(f"✓ sheet sync finished in {time.monotonic() - t0:.0f}s")


def crosscheck_master(cfg: Config, args: argparse.Namespace) -> None:
    """Compare the master workbook with the app's budget rows.

    Outside the lock, after the incremental Sheet step. Local only, so
    ``--no-drive`` does not skip it. The compare finds the workbook itself and
    prints its own report. NON-fatal."""
    if not _sheet_sync_active(cfg, args):
        return
    print("\n━━━ cross-check (master workbook) ━━━")
    if cfg.analyzer_python is None or not cfg.analyzer_python.is_file():
        _warn_skip("cross-check",
                   f"analyzer venv python is missing ({cfg.analyzer_python}); skipping it.")
        return
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        out = str(Path(tmp) / "budget_rows.csv")
        rc = subprocess.run(
            [str(cfg.analyzer_python), "tools/export_budget_rows.py", "--out", out],
            cwd=cfg.analyzer_dir,
        ).returncode
        if rc != 0:
            _warn_skip("cross-check",
                       f"export_budget_rows.py exited {rc}; skipping the compare.")
            return
        rc = subprocess.run(
            [str(cfg.pipeline_python), "tools/sheet_compare.py",
             "--three-way", "--app-csv", out],
            cwd=_PIPELINE_DIR,
        ).returncode
        if rc != 0:
            _warn_skip("cross-check", f"sheet_compare.py exited {rc}.")
            return
    print(f"✓ cross-check finished in {time.monotonic() - t0:.0f}s")


def pinned_urls(data_root: Path) -> list[str]:
    """Extra tabs for --sheet runs: non-comment lines of ``<data_root>/pinned_tabs``
    (e.g. the master budget spreadsheet). Personal URLs, so the file lives in the
    private data root — missing file just means no extra tabs."""
    f = data_root / "pinned_tabs"
    if not f.is_file():
        return []
    return [line.strip() for line in f.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")]


def wait_for_ui(proc: subprocess.Popen, port: int, timeout_s: float) -> None:
    """Block until the UI accepts TCP on ``port``; die clearly if it never does."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            sys.exit(f"✖ UI process exited (code {proc.returncode}) before serving.")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.3)
    proc.terminate()
    sys.exit(f"✖ UI did not start listening on port {port} within {timeout_s:.0f}s.")


def open_browser(url: str) -> str | None:
    """Open ``url`` in the default browser; return the opener used (None if none).

    On WSL the *Windows* side owns the default browser: prefer wslview, then
    explorer.exe (which reports exit code 1 even on success, so launching is
    best-effort). Elsewhere try xdg-open, then Python's webbrowser.
    """
    on_wsl = "microsoft" in platform.uname().release.lower()
    openers = ("wslview", "explorer.exe") if on_wsl else ("xdg-open", "wslview")
    for opener in openers:
        if shutil.which(opener):
            try:
                subprocess.run([opener, url], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return opener
            except OSError:
                continue
    return "webbrowser" if webbrowser.open(url) else None


def step_analyze(cfg: Config, args: argparse.Namespace,
                 extra_urls: tuple[str, ...] = ()) -> int:
    """Launch the Streamlit UI, open the browser (plus ``extra_urls`` as additional
    tabs — the fresh Sheet and any pinned tabs on --sheet runs), and hand the
    foreground to it."""
    print("\n━━━ analyze (spend_analyzer UI) ━━━")
    proc = subprocess.Popen(ui_cmd(cfg, args), cwd=cfg.analyzer_dir)
    url = f"http://localhost:{args.port}"
    try:
        wait_for_ui(proc, args.port, cfg.ui_start_timeout_s)
        print(f"✓ UI serving at {url}")
        if args.no_browser:
            for u in (url, *extra_urls):
                print(f"  open {u} in your browser (--no-browser was set)")
        else:
            for u in (url, *extra_urls):
                used = open_browser(u)
                print(f"  opened {u} via {used}" if used
                      else f"  ⚠ couldn't auto-open a browser — visit {u}")
        print("  Ctrl+C stops the UI (the fetched/categorized data is already saved).")
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        print("\n✓ UI stopped.")
        return 0


def main(argv=None, cfg: Config | None = None) -> None:
    cfg = cfg or default_config()
    args = parse_args(argv, default_port=cfg.ui_port)
    if args.sheet is None:
        args.sheet = _converter_ready(cfg) and not args.no_drive
    if args.sheet_sync is None:
        args.sheet_sync = _converter_ready(cfg)

    # When stdout is redirected (cron, `./run.py > log`), Python block-buffers it and
    # the status lines below would only land at exit — AFTER the components' own
    # (unbuffered) output, scrambling the log. Stream them line by line instead.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    mode = "Drive sync OFF (--no-drive)" if args.no_drive else "Drive sync ON"
    if args.push_data:
        mode += " + data git push"
    if args.sheet:
        mode += " + Sheet upload"
    if _sync_sheet_will_run(cfg, args):
        mode += " + Sheet sync"
    print(f"finance_pipeline — fetch → categorize → analyze   [{mode}]")
    preflight(cfg, args)

    extra_urls: tuple[str, ...] = ()
    with issues.collected(cfg.data_root):
        try:
            with pipeline_lock(cfg.data_root):
                run_step("fetch (transactions)", fetch_cmd(cfg, args),
                         cfg.transactions_dir)
                run_step("categorize (plaid_category_transformer)",
                         categorize_cmd(cfg, args), cfg.transformer_dir)
                convert_ledger(cfg, args)   # optional, non-fatal; before push so it's versioned
                sync_sheet(cfg, args)        # optional, non-fatal; intents land in this commit
                if args.push_data:
                    print("\n━━━ push data (git → origin) ━━━")
                    t0 = time.monotonic()
                    push_data(cfg.data_root)
                    print(f"✓ push data finished in {time.monotonic() - t0:.0f}s")
        except KeyboardInterrupt:
            # The subprocess got the same SIGINT and is already stopping; just exit cleanly
            # instead of dumping a traceback. Nothing is half-written (components write
            # atomically), so a plain re-run resumes from the durable state.
            sys.exit("\n✖ Interrupted — pipeline stopped. Re-run ./run.py to resume.")

        # Sheet upload, the master cross-check, and tab collection happen OUTSIDE
        # the lock. Sheet sync stays inside, before the push, so the intents it
        # appends are in this run's commit. A slow Google API must not block the
        # next scheduled run, and the cross-check only reports.
        if args.sheet:
            sheet_url = upload_sheet(cfg)
            extra_urls = ((sheet_url,) if sheet_url else ()) + tuple(pinned_urls(cfg.data_root))
        crosscheck_master(cfg, args)

    if args.no_ui:
        print("\n✓ Data pipeline complete (--no-ui: skipping the Streamlit step).")
        for u in extra_urls:
            print(f"  open {u} in your browser (--no-ui was set)")
        return

    rc = step_analyze(cfg, args, extra_urls)
    if rc != 0:
        sys.exit(rc)


if __name__ == "__main__":
    main()
