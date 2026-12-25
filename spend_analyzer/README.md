# Spend Analyzer

A local Streamlit app over the transaction archive the rest of this repo produces:
spending, budget, cash flow, merchants, and the review queue that keeps categories right.
It reads the archive read-only and never calls Plaid.

Every transaction has exactly one value in any grouping (necessity, category, subcategory,
merchant, month, person), so every view sums to the same total. `tests/test_cube.py` checks it.

**Stack:** Python, Streamlit, DuckDB, pandas, Plotly.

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
| `views/`, `app.py`, `theme.py`, `viz.py` | Pages, shell, design tokens, formatting |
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

Analyze: **Overview** (the period at a glance, this month's spending pace against a
reference month, biggest category changes) · **Spending** (spend table, click-to-zoom
hierarchy and search all narrowing one transaction list) ·
**Budget** (budget vs actual) · **Merchants** (top merchants, recurring
charges with cadence and next expected date) · **Cash flow** (income vs spending by
month, quarter or year, and a flow diagram of where income went). Maintain: **Review** (sign off new transactions one budget category at a time, fixing outliers in place; fixes become merchant rules on request) · **Suggestions** (accept, keep or re-pick each pending category suggestion) · **Overrides**
(manual overrides + the triage-note queue) · **Rules** (read-only browser over every rule table
that can decide a category) · **Data issues** (settle where a Sheet and the app disagree, and see what the last runs could not read or carry over) · **Checks** (taxonomy coverage and the double-count tie-out).
Each page has its own URL.

### Category provenance — "why is this row this category?"

Every transaction table carries a **Why** column: rule · LLM · review · manual
override · blank = Plaid's own category, with the rule name / intent id alongside
(and a marker for a suggestion pending human review). The fix expander
opens with the full decision chain — Plaid's original → who changed it → final —
including the matched rule's definition inline. The **Rules** tab renders the
transformer's pattern tables (built-in + personal overlay) and merchant memory with
live match/applied/flag counts and a per-rule row inspector, plus the optional
converter's Sheet-only PFC → budget mapping in a clearly-separate section. All
read-only: rule authoring stays a code edit in the owning project.

### Override category — manual edits that stick

Tick **Flag** on a row of any transaction table, or open a merchant detail
(Merchants) → **Override category**: pick the correct category from the transformer's vendored taxonomy, scoped to
*just this transaction*, *every transaction from this merchant* (merged ones included) or
*every transaction whose description contains a phrase*. This app **never edits
records** — the edit is appended as an **intent** to the transformer's append-only log
(`<data root>/plaid_category_transformer/data/manual_edits.jsonl`), which its pipeline
replays on every categorize run. The app replays the same log itself, so an edit shows at
once, survives full re-audits, and a merchant-scope edit covers future transactions too. All overrides are listed (with how
many rows each currently covers, and revocation) in the **Overrides** tab. The
report-only **Note for triage** path remains for merchant-name / tier-grouping
fixes — it never changes records.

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
- `tests/e2e/` uses Playwright for what `AppTest` cannot click: the charts and the table
  grids. Setup: `./venv/bin/playwright install --with-deps chromium`.

Both redirect every write to a temp dir, and a fixture hashes the archive and the intent
log around each test and fails if either changed.

## Security posture

- The server binds to loopback, makes no network call, and has Streamlit telemetry off.
  Fonts are served from `static/`. Merchant logos come from the address Plaid supplies, so
  they load only while "Show logos" is on.
- Bank text (payees, notes) is escaped before it reaches Markdown, and CSV exports are
  escaped against formula injection.
- Files the app writes are `0600`.
- Dependencies are pinned and hash-locked. Regenerate with
  `pip-compile --generate-hashes --allow-unsafe requirements.txt -o requirements.lock.txt`.
