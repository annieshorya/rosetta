# Rosetta

**A governed semantic layer on Databricks.** Three deliberately messy source systems from a fictional
telco (CRM, billing and network usage) are landed in Unity Catalog with Auto Loader and conformed into
one customer model by a Lakeflow Declarative Pipeline with 12 data-quality expectations. Rows that fail
are kept in a quarantine table with the rule they broke, so nothing disappears silently. Later phases add
LLM-proposed column mappings and PII tags (approved through pull requests and written back to Unity
Catalog), an agent that only uses governed data, and the same model running on Snowflake and BigQuery.

All data is synthetic and generated from a seed: the same seed gives byte-identical files everywhere.

## Status

| Phase | What | Status |
|---|---|---|
| 0 | Bundle, CI, repo setup | Done |
| 1 | Messy sources, medallion pipeline, 12 expectations, quarantine | Done, verified against the truth file |
| 2 | LLM-proposed mappings and PII tags, PR approval, Unity Catalog write-back | Planned |
| 3 | LangGraph agent over Unity Catalog functions, MLflow evaluation | Planned |
| 4 | Snowflake and BigQuery targets, cross-platform parity test | Planned |
| 5 | Column masks, row filters, schema drift to pull request | Planned |
| 6 | Databricks App, AI Search, Genie, dashboard | Planned |

## Architecture

```mermaid
flowchart LR
  G["Seeded generator<br/>(Python, stdlib only)"] --> V[("UC volume<br/>landing/raw_files")]
  V -- "Auto Loader" --> B["bronze<br/>4 streaming tables<br/>all strings"]
  B --> C["silver *_conformed<br/>parsed, normalised,<br/>duplicates flagged"]
  C -- "12 expectations" --> S["silver<br/>customer, service,<br/>invoice, usage_event"]
  C -- "failed rows + rule" --> Q["silver.quarantine"]
  S --> GO["gold<br/>customer_360<br/>monthly_revenue<br/>usage_daily"]
```

Everything from bronze to gold is one serverless pipeline ([resources/medallion.pipeline.yml](resources/medallion.pipeline.yml)),
which fits Databricks Free Edition's limit of one active pipeline per type.

## The data

AcmeTel's three systems disagree with each other in the ways real systems do. The default seed produces:

| Feed | Format | Rows landed | Rows in silver | Main problems |
|---|---|---:|---:|---|
| CRM customers | CSV | 5,250 | 5,000 | ids like `CUST-000123`; 200 duplicates; mixed date formats; invalid emails |
| Billing accounts | JSON lines | 6,095 | 6,095 | customer as `C123` or `c-000123`; `opened` as epoch ms or two date formats |
| Billing invoices | JSON lines | 54,581 | 53,510 | money in cents; orphan invoices; missing ids; negative amounts |
| Usage events | JSON lines | 292,698 | 288,372 | keyed only by phone number in two formats; KB vs MB; epoch vs ISO timestamps |

The generator also writes `_meta/truth.json`, which records every problem it injected. The `verify` job
checks the pipeline's tables against it. See [docs/data_README.md](docs/data_README.md) for details.

## The 12 expectations

| # | Table | Expectation | Action |
|---|---|---|---|
| 1 | silver.customer | `customer_key_not_null` | drop |
| 2 | silver.customer_key_check | `customer_key_unique` | fail |
| 3 | silver.customer | `valid_email` | warn |
| 4 | silver.customer | `signup_not_in_future` | drop |
| 5 | silver.invoice | `invoice_id_not_null` | drop |
| 6 | silver.invoice | `amount_non_negative` | drop |
| 7 | silver.invoice | `currency_accepted` | warn |
| 8 | silver.invoice | `invoice_has_known_customer` | drop |
| 9 | silver.usage_event | `event_ts_not_null` | drop |
| 10 | silver.usage_event | `event_ts_not_in_future` | drop |
| 11 | silver.usage_event | `quantity_non_negative` | drop |
| 12 | silver.usage_event | `event_type_accepted` | warn |

Dropped rows go to `silver.quarantine` with the rule names, so for each entity
`conformed rows = silver rows + quarantine rows` ([ADR 002](docs/adr/002-expectations-and-quarantine.md)).

## Repository layout

```
databricks.yml               Asset Bundle: variables and the dev target
resources/                   pipeline and job definitions (setup, load_data, verify)
src/pipelines/               Lakeflow SQL: bronze, silver_conformed, silver, quarantine, gold
src/notebooks/               job notebooks: create objects, generate data, verify against truth
src/rosetta/generator/       seeded generator for the three source systems
src/rosetta/normalise.py     Python mirror of the silver parsing rules, used by the tests
tests/                       pytest: generator, silver rules, SQL and bundle consistency
docs/                        data README and architecture decision records
.github/workflows/           ci (lint, tests, bundle validate) and deploy (bundle deploy on main)
```

## Run it

### Locally (no Databricks needed)

```powershell
py -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
ruff check .
pytest
python -m rosetta.generator --out data/landing --size small
```

### On Databricks Free Edition

Requires the [Databricks CLI](https://docs.databricks.com/dev-tools/cli/install.html).

```powershell
databricks auth login --host https://<your-workspace>.cloud.databricks.com
databricks bundle validate
databricks bundle deploy           # first time: the pipeline fails with CATALOG_DOES_NOT_EXIST, which is expected
databricks bundle run setup        # catalog, schemas and landing volume (once)
databricks bundle deploy           # first time only: now the pipeline and load_data job can be created
databricks bundle run load_data    # generate all batches, then refresh the pipeline
databricks bundle run verify       # compare every table with the truth file
```

To watch Auto Loader pick up files incrementally, load one batch at a time:
`databricks bundle run load_data --params batch=1`, then `batch=2`, then `batch=3`.

If your workspace does not let you create a catalog, set `catalog` to an existing one (for example
`workspace`) under `variables` in `databricks.yml` and deploy again.

## Design decisions

* [ADR 001](docs/adr/001-bronze-keeps-raw-text.md): bronze keeps every column as text
* [ADR 002](docs/adr/002-expectations-and-quarantine.md): drop, fail or warn, and a quarantine for every drop
* [ADR 003](docs/adr/003-seeded-stdlib-generator.md): a seeded, standard-library-only generator

## Results

First full run on Databricks Free Edition, 14 December 2026: seed 42, all three batches, serverless.
`rosetta-verify` passed, so every count below matched `_meta/truth.json` exactly.

| Entity | Rows in bronze | Rows in silver | Rows quarantined |
|---|---:|---:|---:|
| Customer | 5,250 | 5,000 | 250 |
| Service (billing accounts) | 6,095 | 6,095 | 0 |
| Invoice | 54,581 | 53,510 | 1,071 |
| Usage event | 292,698 | 288,372 | 4,326 |
| **Total** | **358,624** | **352,977** | **5,647** |

| Quarantine rule | Rows |
|---|---:|
| `customer:duplicate` | 200 |
| `customer:customer_key_not_null` | 25 |
| `customer:signup_not_in_future` | 25 |
| `invoice:invoice_id_not_null` | 268 |
| `invoice:amount_non_negative` | 268 |
| `invoice:invoice_has_known_customer` | 535 |
| `usage_event:event_ts_not_null` | 1,442 |
| `usage_event:event_ts_not_in_future` | 1,442 |
| `usage_event:quantity_non_negative` | 1,442 |

Warnings that kept the rows: 50 invalid emails, 107 non-AUD invoices, 577 unknown event types.
`gold.customer_360` has 5,000 customers. For each entity, conformed rows = silver rows + quarantine rows.

| Measure | Result |
|---|---|
| Pipeline update (bronze to gold, serverless) | about 70 seconds |
| `load_data` job (generate data, then the pipeline) | about 2 minutes |
