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
| 2 | LLM-proposed mappings and PII tags, PR approval, Unity Catalog write-back | Proposals run and scored; first approval PR next |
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

## Phase 2: the LLM proposes, a pull request approves

```mermaid
flowchart LR
  B["bronze columns"] --> P["profile_columns<br/>shapes + statistics<br/>(no raw values)"]
  P --> L["ai_query<br/>workspace-hosted LLM"]
  L --> M[("meta.mapping_proposals<br/>meta.proposal_eval")]
  M -- "rosetta.semantic export" --> PR["pull request<br/>semantic/mappings.yaml"]
  PR -- "human review + merge" --> A["apply_metadata"]
  A --> UC["Unity Catalog<br/>comments + tags"]
  A --> AU[("meta.audit_log")]
```

1. **Profile.** For every bronze source column the profiler records the type, null and distinct
   percentages, lengths and the most common value *shapes*. `Priya.Nair@Example.com` becomes
   `Aaaaa.Aaaa@Aaaaaaa.aaa`. Raw values are never stored or sent.
2. **Propose.** `ai_query` asks a Databricks-hosted model (Llama 3.3 70B) which business attribute
   each column maps to (from [semantic/model.yaml](semantic/model.yaml)), what it holds, its PII
   category, a confidence and a rationale. The prompt is in [semantic/prompts/](semantic/prompts/).
3. **Score.** The raw answers are compared with a hand-labelled
   [answer key](eval/mapping_answer_key.yaml) before anyone reviews them.
4. **Approve.** `python -m rosetta.semantic export` writes the proposals to
   [semantic/mappings.yaml](semantic/mappings.yaml) and opens a pull request. Low-confidence answers are
   listed first. CI's `validate` step fails while any mapping is invalid. `main` requires that CI job
   (the `test` check), so GitHub blocks the merge, and `apply_metadata` refuses to run on an invalid
   model. In a fork, add the same branch protection rule.
5. **Apply.** After the merge, `apply_metadata` writes column comments and the tags `pii`,
   `pii_category`, `entity`, `source_system` and `approved_in` to Unity Catalog. It changes only what
   differs and logs each change in `meta.audit_log`. PII decided for a source column flows to every
   silver and gold column it feeds.

Why it is built this way: [ADR 004](docs/adr/004-llm-proposals-approved-in-git.md).

## Repository layout

```
databricks.yml               Asset Bundle: variables and the dev target
resources/                   pipeline and jobs (setup, load_data, verify, profile_and_propose, apply_metadata)
src/pipelines/               Lakeflow SQL: bronze, silver_conformed, silver, quarantine, gold
src/metadata/propose.sql     the ai_query call with structured output
src/notebooks/               job notebooks: setup, generate, verify, profile, propose, evaluate, apply
src/rosetta/generator/       seeded generator for the three source systems
src/rosetta/semantic/        semantic model, profiler rules, prompt, proposals, scoring, apply plan, CLI
src/rosetta/normalise.py     Python mirror of the silver parsing rules, used by the tests
semantic/                    model.yaml (people), mappings.yaml (LLM + review), prompts/, proposals/
eval/                        hand-labelled answer key for the proposals
tests/                       pytest: generator, silver rules, SQL, bundle, semantic model, privacy, apply
docs/                        data README and architecture decision records
.github/workflows/           ci, deploy (deploy + apply on main), propose-metadata (manual)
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

### Phase 2: propose, approve, apply

```powershell
databricks bundle run profile_and_propose       # profile, ask the LLM, score against the answer key
pip install -e ".[databricks]"
python -m rosetta.semantic export               # from main: YAML on a new branch + pull request
# review and merge the pull request, then (the deploy workflow does this when secrets are set):
databricks bundle run apply_metadata --params "pr=<number>,git_sha=<merge commit>"
```

`python -m rosetta.semantic validate` checks the YAML locally; `export --no-pr` writes the files
without touching Git. The `propose-metadata` GitHub Action runs the first three steps from the Actions tab.

## Design decisions

* [ADR 001](docs/adr/001-bronze-keeps-raw-text.md): bronze keeps every column as text
* [ADR 002](docs/adr/002-expectations-and-quarantine.md): drop, fail or warn, and a quarantine for every drop
* [ADR 003](docs/adr/003-seeded-stdlib-generator.md): a seeded, standard-library-only generator
* [ADR 004](docs/adr/004-llm-proposals-approved-in-git.md): the LLM proposes, a pull request approves, CI applies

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

### Phase 2: raw LLM proposals vs the answer key

`rosetta-profile-and-propose`, 16 December 2026: Llama 3.3 70B (workspace-hosted), prompt v1,
temperature 0, 33 bronze columns. Scored before any human review. Both runs are kept in `meta.proposal_eval`.

| Measure | Target | Run 1 | Run 2 |
|---|---|---:|---:|
| Mappings correct | 80% | 31 of 33 (94%) | 32 of 33 (97%) |
| PII columns flagged (recall) | 95% | 10 of 10 | 10 of 10 |
| PII category exactly right | | 10 of 10 | 10 of 10 |
| Non-PII columns flagged as PII | | 3 | 1 |
| Malformed or low-confidence answers | | 2 | 1 |

What the model got wrong, and what caught it:

* `client_ref` (billing) was mapped to the CRM's own customer id instead of the customer key it
  feeds; it scored 0.8 confidence, so only the answer-key table in the PR description flags it.
  This is why a person approves every mapping.
* `state` was flagged as address PII. The answer key says a state alone identifies no one; the
  reviewer decides.
* Twice the model returned a broken answer (`{"pii_category": "none', "}`, nothing else). The parser
  reads the unambiguous word and lists the answer under "Needs attention". Until a person writes the
  missing description, CI's `validate` step fails and `apply_metadata` refuses to run.
* Run 1 left `amount_cents` unmapped because the target is in dollars. Run 2 mapped it correctly.
  The only difference was one attribute description in the target list, so small prompt changes
  move the answers. Keep every run's score.

Privacy check: none of the 24,635 distinct personal values in bronze (names, emails, phone numbers,
dates of birth, addresses; five characters or longer) appears in any of the 33 prompts.

`apply_metadata` dry run against the live catalog: 294 comment and tag changes planned. Every
bronze, silver and gold table is described by the model. 98 columns are waiting for their PII
decision, which arrives with the first approved proposals PR.
