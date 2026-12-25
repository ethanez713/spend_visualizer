# finance_pipeline

**The end-to-end entry point** for the personal-finance stack. One command fetches
everything new from Plaid, audits/corrects the categories, persists both the raw and
the categorized stores (locally **and** to Google Drive), then serves the Spend
Analyzer UI and opens it in your default browser:

```bash
# The entire pipeline: fetch → categorize → budget ledger → data-repo push
#   → incremental Google Sheet → Streamlit UI (+ Sheet + pinned tabs)
./run.py

./run.py --no-sheet --no-push-data                        # data steps + UI only
```

The Sheet step is on by default only when a converter is configured; without one
it is skipped (an explicit `--sheet` fails preflight instead).

This component is deliberately thin — just preflight + choreography over the sibling
component directories, which own all the domain logic. It needs **only the Python standard
library**: each component runs as a subprocess under its **own venv**, from its own
repo root.

## What a run does

```
 1. fetch        transactions/           /transactions/sync (cursor-based: ALL new/changed
    │                                    rows since the last run) → raw xz archive →
    │                                    reconcile vs Drive remote (Plaid = golden repair)
    │                                    → durable store in its own data/ → Drive push
    │                                    (transactions.jsonl + transactions.csv revisions)
    ▼
 2. categorize   plaid_category_         adopt Drive head (other machine's audits +
    │            transformer/            intent log) → incremental audit of new/changed
    │                                    rows (mechanical rules; `--llm` adds a local model
    │                                    that only flags) → transactions_categorized
    │                                    .{jsonl,csv} + flagged_for_review.csv
    │                                    → Drive push (new revisions)
    ▼
2b. convert      converter/  (optional)  regenerate the budget ledger from the categorized
    │                                    store (refresh.py --all --no-upload):
    │                                    PFC → the established budget's categories →
    │                                    <data_root>/spend_analyzer/data/budget_ledger.csv.
    │                                    Skipped unless a converter is configured; local-only
    │                                    and non-fatal (it only derives a view).
    ▼
2c. sheet        converter/  (default)   upload everything earlier Sheets don't hold as a
    │                                    new Google Sheet (skipped without a converter); the Sheet
    │                                    URL comes back via --url-file and opens as an
    │                                    extra browser tab, plus any URLs pinned in
    │                                    <data_root>/pinned_tabs. Non-fatal.
    ▼
 3. analyze      spend_analyzer/         Streamlit UI over the CATEGORIZED store
                                         (http://localhost:8501) + default browser opened
```

**Drive safety model:**

- **raw** — reconcile conflicts are first repaired from Plaid (the golden source, via a
  bounded `/transactions/get`); only conflicts Plaid *cannot confirm* stop the run
  (non-zero exit), **before** the durable store or Drive is touched.
- **categorized** — two machines may legitimately write it (a scheduled server run and
  occasional desktop review), so each Drive-enabled run starts by **adopting the
  Drive head**: remote-only rows are taken, local-only rows are kept, a conflicting row
  goes to the side audited most recently, and the manual-edits intent log is
  union-merged alongside. A pull
  failure stops the run; `--force-push` skips adoption and declares the local store
  authoritative (e.g. restoring from a known-good local copy after offline runs).

## Flags

| flag | effect |
|---|---|
| `--no-drive` | keep everything off Google: no Drive pull/reconcile/push in any component, no Sheet sync, and no Sheet upload unless `--sheet` asks for it. Plaid is still fetched, and the data repo is still pushed unless `--no-push-data` |
| `--llm` | run the transformer's local-LLM review stage, which is off by default |
| `--no-llm` | say explicitly what the default already does: rules only, rows stamp as fully audited |
| `--llm-defer` | rules-only now, rows stay LLM-pending so a later `--llm` run audits them (the three LLM flags exclude each other) |
| `--force-push` | skip the transformer's Drive head adoption: local store wins |
| `--no-convert` | skip the optional budget-ledger regen even if a converter is configured |
| `--no-sheet` | skip the converter's Google-Sheet upload (on by default when a converter is configured), which also opens the fresh Sheet + `<data_root>/pinned_tabs` URLs as extra browser tabs |
| `--no-sheet-sync` | skip the Sheet edit sync (2d) and the master cross-check (2e); both are on by default when a converter is configured, and `--no-drive` skips only 2d |
| `--no-ui` | stop after the data steps (e.g. for scheduled runs) |
| `--no-push-data` | skip committing the data-root git repo (if dirty) and pushing it to its `origin` after the data steps (on by default; no remote ⇒ warn, commit locally). Pass it on any machine that isn't the data repo's sole pusher |
| `--no-browser` | serve the UI but don't open a browser |
| `--port N` | Streamlit port (default 8501) |

The data steps (and the data push) run under an exclusive lock on
`<data_root>/.pipeline.lock`, so a scheduled run and a manual one can't
interleave on the same machine; a second run exits immediately with a clear
message. The categorizer's `--review`, `--edit` and `--claude-apply` sessions hold the
same lock until they end, so a scheduled run skips its turn while one is open. The lock is released before the UI step. Scheduled/server runs are
`deploy/`'s job — see `deploy/RUNBOOK.md`.

Interactive review of flagged categorizations is *not* part of the pipeline — run it
directly when you want to work the queue:
`cd plaid_category_transformer && ./.venv/bin/python categorize.py --review`
(paths relative to the monorepo root)

## Optional: external budget ledger (step 2b)

If you keep your budget in a *different* category set than this stack's built-in
`tier1` taxonomy, point the pipeline at an external **converter** project that maps the
categorized store onto those categories. When configured, the pipeline runs the
converter after categorize (inside the lock, before the data push) to regenerate
`<data_root>/spend_analyzer/data/budget_ledger.csv`, which the Spend Analyzer's Budget
tab reads when `ledger.csv` is set in its `budget.yaml` (see spend_analyzer's README).

- **Configure it** with `$SPEND_VISUALIZER_CONVERTER`, or the first non-comment line of
  `<data_root>/converter_root` — a plain-text pointer (this orchestrator stays
  stdlib-only, so the pointer lives outside the analyzer's YAML). Both live in the
  private data root, so this repo stays generic. Unset ⇒ the step is simply skipped.
- The step runs the converter as `refresh.py --all --no-upload` under its own venv: no
  Google-Sheet egress, and no fetch — the converter never fetches; this pipeline *is*
  its upstream (invocation is deliberately one-directional, pipeline → converter). It is
  **non-fatal** — a converter hiccup warns loudly and the run continues (it derives a
  view; it never touches the source stores). `--no-convert` skips it outright.

### The incremental Sheet (step 2c)

With a converter configured, `./run.py` also runs it in its incremental Sheet mode
(`refresh.py --url-file …`, upload ON): a new Sheet named `plaid_<since>_<until>` with
every settled row no earlier Sheet holds, up to today. Pending rows wait until they
settle; a pending row an earlier Sheet already holds that settles differently or
disappears gets a warning row naming the stale row to delete by hand (the converter's
`sheet_state` module explains the bookkeeping, kept in
`<data_root>/sheet_exports/manifest.jsonl`). Nothing new means
no Sheet. Then it opens **all**
the review tabs at once: the Streamlit UI, the freshly uploaded Google Sheet,
and every URL listed in `<data_root>/pinned_tabs` (one per line, `#` comments allowed —
e.g. the master budget spreadsheet; personal URLs, so the file lives in the private
data root). The step runs *outside* the pipeline lock (it's read-only over the store)
and is non-fatal. Each run with something new uploads a **new** Sheet, so pass
`--no-sheet` for runs that shouldn't export.

### Sheet edit sync (step 2d) and the master cross-check (step 2e)

Correct a category in whichever place is at hand. A category re-picked, a row deleted, a
note typed or a row added in a `plaid_*` Sheet becomes a budget edit in the app on the
next run. A budget category, exclusion or note set in the analyzer is written into the
Sheet that holds the row; an exclusion deletes the row. When both sides changed the same
cell differently since they last agreed, the run reports it and changes neither. Choose the
value you want on the analyzer's **Data issues** page, and the next run writes it to every
Sheet that still exists; the values you did not choose stay in
`<data_root>/sheet_sync/settled.jsonl`. Only one-transaction edits move —
turning a pattern into a merchant rule stays a decision in the analyzer's Rules tab.
Deleting a Sheet keeps the edits you made in it, and one that disagrees with the app or
with another Sheet is a conflict like any other. A Sheet that loses most of its rows at
once is held until you confirm that you meant it.

A damaged file, or one that is missing although it existed before, stops the step before
anything is written, and the message says how to restore it. Every such problem in any step
is repeated at the end of the run and stays on the Data issues page until you mark it as
seen.

The step runs the converter's `mine_edits.py`, the analyzer's `tools/sheet_sync.py`, then
the converter's `push_edits.py`, inside the pipeline lock so the imported edits are in
that run's data push. State and reports live in `<data_root>/sheet_sync/`
(`conflicts.jsonl` and `problems.jsonl` list what was left for you).

One-time setup:

- **Enable the Google Sheets API** in the converter's Google Cloud project (APIs &
  Services → Library → Google Sheets API). It hides the `ID` column on upload and writes
  cells; the token's `drive.file` scope already covers the Sheets this app created.
  Without it, uploads still work, the `ID` column stays visible, and pushes are reported
  as failed.
- **Review the first import.** Until the sync has state, each run only previews what it
  would import from the Sheets that already exist. Read the listing, then apply it once:
  `cd spend_analyzer && ./venv/bin/python -m tools.sheet_sync --accept-backfill`.

The cross-check (2e) compares three things: the master Financials workbook, the plaid
Sheets as edited, and the app's budget rows. It prints rows missing on one side,
category disagreements and monthly totals that differ, and writes the findings to
`<data_root>/sheet_compare/`. It reads the newest `~/downloads/Financials*.xlsx` (File →
Download → Microsoft Excel), so download a fresh copy before a run you want checked. An
old download is still compared, with a note of its age. It is local and report-only.

## First-run notes

- Banks must already be linked (`transactions/`: `./venv/bin/python app.py --user <name>`;
  each linked Item belongs to that user, and every fetched record is stamped with it
  as `txn_owner`).
- Data fetched before multi-user support has no owner stamps — back-fill once with
  `python3 tools/migrate_multiuser.py --owner <name> --dry-run` (then `--yes`). The fetch refuses
  to run on un-stamped tokens until then.
- Google Drive credentials must exist in `transactions/.secrets/` (see persister's
  README for the one-time OAuth setup; persister itself is a pure library and holds
  no state). Preflight seeds `plaid_category_transformer/.secrets/` from there
  (local copy, `0600`) so the transformer can push too.
- `--llm` needs `ollama serve` and the `qwen2.5:7b` model; without them the run prints a
  warning and uses the rules alone. Its first run over a whole history takes minutes.

## Layout

```
.
├── run.py            # entry-point shim → src/pipeline.py
├── src/
│   ├── pipeline.py   # preflight + the steps (incl. optional convert) + CLI + the lock
│   ├── git_push.py   # data push: snapshot-commit + push the data-root repo
│   └── config.py     # where the component repos/venvs, data root, + optional converter live
└── tests/            # offline: fake component repos + a local bare "GitHub" in tmp dirs
```

## Tests

```bash
python3 -m venv venv && ./venv/bin/pip install --require-hashes -r requirements.lock.txt   # once
./venv/bin/python -m pytest -q
```

Fast, offline, deterministic: the components are replaced by fake executables in tmp
dirs that record how they were invoked; no network, no real data, no real Drive.

## Security posture

The orchestrator itself holds no secrets and adds no
dependencies; Drive egress is the components' own (notice-printing, opt-out via
`--no-drive`). The credential seeding copy is local-only and
re-applies `0600`/`0700` perms.
