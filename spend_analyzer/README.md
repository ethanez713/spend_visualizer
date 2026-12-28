# Spend Analyzer

A local Streamlit app over the transaction archive the rest of this repo produces:
spending, budget, cash flow, merchants, and the review queue that keeps categories right.
It reads the archive read-only and never calls Plaid.

Every transaction has exactly one value in any grouping (necessity, category, subcategory,
merchant, month, person), so every view sums to the same total. `tests/test_cube.py` checks it.

**Stack:** Python, Streamlit, DuckDB, pandas. Tables and charts are small local
scripts in `ui/`, with no charting library.

## Architecture

```
archive file (read-only)  →  ingest/  →  enrich.py  →  cube.py  →  views/
                             dedupe,     categories,   one rollup   one module
                             normalize   flow, people  engine       per page
```

The archive file is the only contract with the collector, so the two run on independent
schedules. The one coupling is deliberate: category edits go through the transformer's own
`src/manual.py`, so the app and the categorizer cannot disagree about what an edit means.

| Module | Role |
|---|---|
| `ingest/` | Archive lines to deduplicated `CanonicalTransaction`s |
| `taxonomy.py`, `enrich.py` | Category tiers, income/spend/excluded, recurrence, merchant merges |
| `cube.py`, `data.py` | The rollup engine, and the assembly of config + archive + edits into it |
| `budget_model.py`, `budget_edits.py`, `budget_table.py` | Budget category of every row, household overrides, the budget figures |
| `manual_edits.py`, `merchant_merge.py`, `signoff.py` | Decisions made in the app, appended to the transformer's intent log |
| `ledger.py`, `legacy.py` | Optional external ledger, and imported history from before the archive |
| `sheet_merge/` | Three-way merge between uploaded Google Sheets and budget edits |
| `periods.py`, `insights.py`, `recurring.py` | Period arithmetic, comparisons, next expected charge |
| `rules_bridge.py` | Read-only view of the transformer's rule tables |
| `views/`, `app.py` | Pages and shell |
| `ui/`, `theme.py`, `viz.py` | The shared table, charts, figure strip and dialogs, the design tokens, formatting |
| `config/` | Project config. Personal config (`accounts.yaml`, `budget.yaml`) lives under the data root |
| `tools/` | Account stubs, demo data, screenshots, Sheet sync, budget export |

## Setup

```bash
python3 -m venv venv
./venv/bin/pip install --require-hashes -r requirements.lock.txt
./venv/bin/python -m tools.gen_accounts   # account_id stubs from the collector's CSV; keeps your edits
```

Then **edit `<data root>/spend_analyzer/config/accounts.yaml`** to map each
`account_id` to a `person`, friendly `name`, and `type` (`person` is pre-seeded
from each record's `txn_owner` stamp where present). Optionally tune category
groupings in `config/taxonomy.yaml` — editing it **never recategorizes data**;
only the rollup changes.

`config/app.yaml → archive_paths` points at the transaction archive to analyze;
relative paths resolve from the **data root**. Default: the **category-corrected**
store from `plaid_category_transformer`
(`plaid_category_transformer/data/transactions_categorized.jsonl`) — full raw
Plaid records with audited `personal_finance_category` values applied in place,
produced by the `../finance_pipeline` orchestrator (or by running `categorize.py`
directly). To analyze the uncorrected feed instead, point it at the collector's
`transactions/data/transactions_raw.jsonl.xz`.

### Budget categories

The **Budget** page uses its own categories, computed from Plaid's by
`config/budget_model.yaml` and the `pinned` merchants in the personal `budget.yaml`
([example](config/budget.example.yaml)). A household edit to a transaction, merchant or
phrase overrides both.

If another tool already categorizes your ledger, point the page at its CSV and a **Source**
switch appears:

```yaml
# <data root>/spend_analyzer/config/budget.yaml
ledger:
  csv: spend_analyzer/data/budget_ledger.csv   # relative paths resolve from the data root
```

The ledger carries only date, person, category and amount, so only the date and person
filters apply to it. A missing CSV warns and falls back to the budget model.

## Run

```bash
./run.sh                        # or: ./venv/bin/streamlit run app.py
```

This opens the archive as it stands. `../finance_pipeline/run.py` fetches and categorizes
first, then opens it.

| Page | Holds |
|---|---|
| **Month** | One month: spending by day against a reference month, categories against budget, largest charges, bills still to come |
| **Spending** | Any grouping by month, treemap or wheel, and the charges behind whatever is picked |
| **Budget** | Categories against their goals, by month and year, projects, adjustments |
| **Merchants** | One merchant's history, merging duplicate names, repeating charges with their next date |
| **Cash flow** | Income against spending by month, quarter or year, and where the income went |
| **Review** | Sign off charges by shop or by budget line; a fix can become a rule |
| **Suggestions** | Accept, keep or re-pick each pending category suggestion |
| **Conflicts** | Settle where a Sheet and the app disagree, and see what the last runs could not read or carry over |
| **Overrides** | Every edit made in the app, with how many charges it covers and a way to revoke it; triage notes |
| **Rules** | Every rule table that can decide a category, read-only; writing a phrase rule |
| **Checks** | Taxonomy coverage and the double-count tie-out |
| **Settings** | Theme, opening page and period, goals, accounts, what is left out of totals |

Each page has its own URL.

### Why a charge has its category

**Reasons** above a transaction table adds who decided each category (a rule, the LLM, a
review, an override, or the bank) and marks suggestions that wait for a review. **Fix** on a
row opens with the whole chain, from the bank's original to the final category, and the rule
that matched. The Rules page is read-only over the transformer's tables; changing those is a
code edit in the owning project.

### Fixing a category

**Fix** on any charge sets its category for *this charge*, *every charge from this merchant*
(merged names included) or *every charge whose description contains a phrase*, or sets only
its budget line. The app **never edits records**: a fix is appended as an **intent** to the
transformer's append-only log
(`<data root>/plaid_category_transformer/data/manual_edits.jsonl`), which its pipeline
replays on every categorize run. The app replays the same log, so a fix shows at once,
survives full re-audits, and a merchant fix covers future charges. **Note for triage**
records a wrong merchant name or grouping for someone to fix in the code, and changes nothing.

## Tests

```bash
./venv/bin/python -m pytest -q                    # unit + headless UI
./venv/bin/python -m pytest tests/e2e -m e2e -q   # real browser, opt-in
```

The UI suites need an archive to open and skip without one. The demo data is enough:

```bash
./venv/bin/python -m tools.gen_demo_data --out /tmp/spend-demo
SPEND_VISUALIZER_DATA=/tmp/spend-demo ./venv/bin/python -m pytest -q
```

- `tests/ui/` drives the real `app.py` through Streamlit's `AppTest`: filters, drill-down,
  every edit form, and the exact intents written.
- `tests/e2e/` uses Playwright for what `AppTest` cannot click: the charts, the tables,
  the keyboard and the layout. Setup: `./venv/bin/playwright install --with-deps chromium`.

Both redirect every write to a temp dir, and a fixture hashes the archive and the intent
log around each test and fails if either changed.

## Security posture

- The server binds to loopback, makes no network call, and has Streamlit telemetry off.
  Fonts are served from `static/`. Merchant logos come from the address Plaid supplies, so
  they load only while "Logos" on the Merchants page is on.
- Bank text (payees, notes) is escaped before it reaches Markdown, and CSV exports are
  escaped against formula injection.
- Files the app writes are `0600`.
- Dependencies are pinned and hash-locked. Regenerate with
  `pip-compile --generate-hashes --allow-unsafe requirements.txt -o requirements.lock.txt`.
