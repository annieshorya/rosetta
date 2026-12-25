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
| 2 | LLM-proposed mappings and PII tags, PR approval, Unity Catalog write-back | Done; first proposals approved in PR 2 and applied |
| 3 | LangGraph agent over Unity Catalog functions, MLflow evaluation | Done; agent evaluated on Databricks |
| 4 | Snowflake and BigQuery targets, cross-platform parity test | Done; all three platforms give the same answers |
| 5 | Column masks, row filters, schema drift to pull request | Done; checked on Databricks as different users |
| 6 | Databricks App, AI Search, Genie, dashboard | Live on Databricks; note search works for the owner only |

## Architecture

```mermaid
flowchart LR
  G["Seeded generator<br/>(Python, stdlib only)"] --> V[("UC volume<br/>landing/raw_files")]
  V -- "Auto Loader" --> B["bronze<br/>5 streaming tables<br/>all strings"]
  B --> C["silver *_conformed<br/>parsed, normalised,<br/>duplicates flagged"]
  C -- "12 expectations" --> S["silver<br/>customer, service,<br/>invoice, usage_event"]
  C -- "failed rows + rule" --> Q["silver.quarantine"]
  B -- "call notes,<br/>redacted" --> GO
  S --> GO["gold<br/>customer_360, customer_risk<br/>invoice_history, usage_daily<br/>monthly_revenue, call_notes"]
  GO --> X["AI Search index"]
  GO --> F["6 governed functions"]
  X --> F --> A["churn agent<br/>chat app"]
  GO --> N["Genie space"]
  Q --> D["quality and governance<br/>dashboard"]
```

The same gold tables are also compiled to Snowflake and BigQuery (Phase 4), except for the call notes.

Everything from bronze to gold is one serverless pipeline ([resources/medallion.pipeline.yml](resources/medallion.pipeline.yml)),
which fits Databricks Free Edition's limit of one active pipeline per type.

## The data

AcmeTel's three systems disagree with each other in the ways real systems do. The default seed produces:

| Feed | Format | Rows landed | Rows in silver | Main problems |
|---|---|---:|---:|---|
| CRM customers | CSV | 5,250 | 5,000 | ids like `CUST-000123`; 200 duplicates; mixed date formats; invalid emails |
| Billing accounts | JSON lines | 6,095 | 6,095 | customer as `C123` or `c-000123`; `opened` as epoch ms or two date formats |
| Billing invoices | JSON lines | 54,581 | 53,510 | money in cents; orphan invoices; missing ids; negative amounts |
| Call notes | JSON lines | 2,000 | 2,000 | free text; a third contain the customer's own personal details |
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

## Phase 3: an agent that can only use governed data

```mermaid
flowchart LR
  G["gold<br/>customer_360, customer_risk<br/>invoice_history, usage_daily"] --> F["4 Unity Catalog functions<br/>schema ai"]
  F --> T["LangGraph agent<br/>model, tools, guard"]
  Q["25 questions<br/>expected facts from SQL"] --> E["MLflow evaluation"]
  T --> E --> M[("meta.agent_eval")]
```

A churn assistant for a retention team. It answers questions such as "Why is customer 4980 at risk of
leaving?" and its only tools are four SQL functions ([src/agent/tools.sql](src/agent/tools.sql)):

| Function | Returns |
|---|---|
| `get_customer_summary` | segment, plans, spend, usage change, late payments, risk band |
| `get_billing_history` | invoices with payment status, up to 12 months |
| `get_usage_trend` | data, voice and SMS per 7-day period, up to 12 periods |
| `list_at_risk_customers` | high-risk customers by segment or plan, with the total count |

The functions read gold only and never return a name, email, phone number or date of birth. A last step
in the graph removes contact details from the answer in case the model repeats one from the question.

**Churn risk** is one rule, defined once in `gold.customer_risk`: mobile data down more than 40% in 30
days, and 2 or more late payments in 6 months. Both make a customer high risk, one makes them medium.

**Evaluation.** Each expected fact in [eval/agent_questions.yaml](eval/agent_questions.yaml) is a query
over gold, so it stays right when the data is regenerated. Plain code checks the numbers, the tools
called and contact details; LLM judges score correctness, relevance and personal data.

Why it is built this way: [ADR 005](docs/adr/005-agent-uses-governed-functions-only.md).

## Phase 4: one pipeline, three platforms

```mermaid
flowchart LR
  P["src/pipelines<br/>Databricks SQL"] --> C["compiler<br/>sqlglot + rewrites"]
  M["semantic model<br/>descriptions, PII"] --> C
  C --> S["Snowflake<br/>tables, tags, masking"]
  C --> B["BigQuery<br/>tables, descriptions"]
  P --> D["Databricks"]
  S --> T["parity test<br/>10 metrics"]
  B --> T
  D --> T
```

The Snowflake and BigQuery versions are compiled from the SQL that runs on Databricks, so each rule is written
once. The result is committed in [generated/](generated/), and CI fails if it is out of date.

* **Same data.** Each platform loads the same seeded files into text-only bronze tables.
* **Same rules.** A translation that would change an answer is rewritten and tested. For example, Snowflake's own
  `ADD_MONTHS` turns 30 November minus 6 months into 31 May, where Databricks gives 30 May.
* **Same governance.** Column descriptions and PII categories come from the approved mappings. On Snowflake
  every PII column is tagged. Masking policies attached to that tag are generated too, but need Enterprise
  Edition, so they have not been run.
* **Checked twice.** A deploy compares every table with the truth file, then `parity` compares 10 metrics
  (customers, revenue by month, data use, quarantined rows by rule, churn risk and others) with Databricks.

Why it is built this way: [ADR 006](docs/adr/006-one-pipeline-compiled-to-three-platforms.md).

## Phase 5: masked personal data, and schema drift that opens a pull request

```mermaid
flowchart LR
  M["approved mapping<br/>pii: email"] --> T["tag on every column<br/>pii_category = email"]
  T --> K["catalog policy<br/>mask_email"]
  K --> R["pii_readers: clear value<br/>everyone else: ***@example.com"]
  S["source adds a column"] --> H["tag: unreviewed<br/>hidden completely"]
  H --> L["LLM proposes<br/>mapping + PII"]
  L --> PR["pull request"]
  PR -- "human review + merge" --> M
```

**Masking.** One Unity Catalog policy per PII category masks every column with that tag, in bronze, silver and gold.
The tags come from the approved mappings, so approving a mapping decides its mask.
[semantic/access.yaml](semantic/access.yaml) says who sees clear values and
[src/governance/functions.sql](src/governance/functions.sql) what everyone else sees:

| Category | Shown as |
|---|---|
| name, address | `***` |
| email | `***@example.com` |
| phone | `*** *** 678` |
| date of birth | `1987-01-01` (the year is kept) |
| several kinds at once, or not reviewed yet | NULL |

**Row filter.** Members of `rosetta_nsw_team` see only NSW customers, in every table that has the state column. The
agent's functions follow the same rule, because policies apply to the person asking.

**Schema drift.** A daily GitHub workflow compares bronze with `semantic/mappings.yaml`. A column nobody has approved is
hidden straight away. The LLM proposes a mapping from its shapes, and the workflow opens a pull request. The same
columns are proposed once.

Why it is built this way: [ADR 007](docs/adr/007-tags-drive-masks-and-drift-is-hidden-first.md).

## Phase 6: four ways in, one set of rules

```mermaid
flowchart LR
  P["a person"] --> A["chat app<br/>churn agent"]
  P --> N["Genie space"]
  P --> D["dashboard"]
  A --> F["governed functions"]
  F -- "note ids only" --> X["AI Search"]
  F --> U["Unity Catalog<br/>masks + row filter<br/>for that person"]
  N --> U
  D --> U
```

* **Call notes.** Support agents' notes are redacted in silver, then indexed with AI Search. The agent has two new
  functions: `get_call_notes` for one customer and `search_call_notes`, which finds notes by meaning, such as "calls
  keep dropping at home".
* **Chat app.** A Streamlit page over the Phase 3 agent. It acts as the person using it and shows which functions each
  answer came from ([app/](app/)).
* **Genie space.** Questions in plain language over five gold tables, with the personal columns left out.
* **Dashboard.** One page for data quality (rules, failures, quarantine) and one for governance (personal data columns,
  audit log, drift, agent scores).

The search index knows nothing about masks or row filters, so it is only asked which notes are closest. The text is
read from a filtered table. Only the owner may use the index for now, so the search refuses everyone else. Phase 5 also left three gold tables without a state column, and so without a row filter.
They have one now.

Why it is built this way: [ADR 008](docs/adr/008-every-door-uses-the-viewers-own-access.md).

## Repository layout

```
databricks.yml               Asset Bundle: variables and the dev target
resources/                   pipeline and jobs (setup, load_data, verify, profile_and_propose, apply_metadata,
                             agent_eval, detect_drift, search_index), app, Genie space, dashboard
app/                         the chat page; requirements.txt in the root is its pinned package list
src/pipelines/               Lakeflow SQL: bronze, silver_conformed, silver, quarantine, gold, call_notes
src/dashboards/, src/genie/  definitions of the dashboard and the Genie space
src/metadata/propose.sql     the ai_query call with structured output
src/agent/                   tools.sql: the agent's Unity Catalog functions
src/governance/              functions.sql: what a masked value looks like, and the row filter
src/notebooks/               job notebooks: setup, generate, verify, profile, propose, evaluate, protect, apply, drift, agent
src/rosetta/agent/           LangGraph graph, tool allow-list, contact-detail guard, scoring
src/rosetta/compiler/        Databricks SQL to Snowflake and BigQuery, loaders, parity test
src/rosetta/generator/       seeded generator for the three source systems
src/rosetta/semantic/        semantic model, profiler rules, prompt, proposals, scoring, apply plan, policies, drift, CLI
src/rosetta/normalise.py     Python mirror of the silver parsing rules, used by the tests
semantic/                    model.yaml and access.yaml (people), mappings.yaml (LLM + review), prompts/, proposals/
eval/                        hand-labelled answer key for the proposals, questions for the agent, parity metrics
generated/                   compiled Snowflake and BigQuery SQL (do not edit)
tests/                       pytest: generator, silver rules, SQL, bundle, semantic model, privacy, apply
docs/                        data README and architecture decision records
.github/workflows/           ci, deploy (deploy + apply on main), propose-metadata (manual),
                             parity (manual), schema-drift (daily)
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

### Phase 3: the agent and its evaluation

```powershell
databricks bundle deploy
databricks bundle run medallion                             # builds the two new gold tables
databricks bundle run agent_eval --params "max_questions=3" # pilot
databricks bundle run agent_eval                            # all questions
```

### Phase 4: Snowflake, BigQuery and the parity test

```powershell
pip install -e ".[platforms]"
python -m rosetta.compiler build                   # after changing src/pipelines/ or semantic/
python -m rosetta.generator --out data/landing     # the same files Databricks loads

$env:SNOWFLAKE_ACCOUNT = "<organisation>-<account>"
$env:SNOWFLAKE_USER = "<user>"
$env:SNOWFLAKE_PRIVATE_KEY_PATH = "<path to .p8>"  # leave out to sign in with a browser
python -m rosetta.compiler deploy snowflake
python -m rosetta.compiler protect --tags-only     # PII tags; without the flag also masking (Enterprise Edition)

gcloud auth application-default login
$env:BIGQUERY_PROJECT = "<project id>"
python -m rosetta.compiler deploy bigquery

python -m rosetta.compiler measure databricks      # repeat for snowflake and bigquery
python -m rosetta.compiler parity
```

Everything fits the BigQuery sandbox, which needs no billing account. Its tables expire after 60 days; run
`deploy` again to rebuild them.

### Phase 5: masks, row filter and schema drift

`apply_metadata` creates the policies, so the deploy workflow keeps them up to date. The groups in
`semantic/access.yaml` must be account-level groups. One that does not exist is skipped with a warning.

```powershell
databricks bundle run apply_metadata                       # governed tags, functions, policies, then the tags
databricks bundle run load_data --params "reset=true,batch=1,schema_drift=true"
databricks bundle run medallion --full-refresh-all         # the files were replaced, so start again
databricks bundle run load_data --params "schema_drift=true"   # batches 2 and 3: billing now sends billing_email
databricks bundle run detect_drift                         # hide it, compare, ask the LLM
python -m rosetta.semantic export --drift                  # pull request (the schema-drift workflow does this)
```

To compare what two people see, run `src/notebooks/who_sees_what.py` as each of them, for example in a job with
`run_as` set to a service principal. For the workflow, turn on "Allow GitHub Actions to create and approve pull
requests" under Settings, Actions, General. GitHub holds the tests on a pull request opened by a workflow until you
approve the run on its page.

### Phase 6: search, app, Genie space and dashboard

A workspace that already has data needs one full reload, because the source files gain call notes.

```powershell
databricks bundle deploy                                   # also creates the app, Genie space and dashboard
databricks bundle run load_data --params "reset=true"      # new source files, call notes included
databricks bundle run medallion --full-refresh-all         # the files were replaced, so start again
databricks bundle run apply_metadata                       # tags for the new columns
databricks bundle run verify                               # also checks that no note kept its customer's details
databricks bundle run search_index                         # the first run can take an hour
databricks bundle run agent_eval                           # all 29 questions
databricks bundle run churn_assistant                      # starts the app and prints its address
```

To try the page on a laptop, set `DATABRICKS_WAREHOUSE_ID`, then `pip install -r app/requirements.in` and
`streamlit run app/app.py`. It uses your CLI login.

## Design decisions

* [ADR 001](docs/adr/001-bronze-keeps-raw-text.md): bronze keeps every column as text
* [ADR 002](docs/adr/002-expectations-and-quarantine.md): drop, fail or warn, and a quarantine for every drop
* [ADR 003](docs/adr/003-seeded-stdlib-generator.md): a seeded, standard-library-only generator
* [ADR 004](docs/adr/004-llm-proposals-approved-in-git.md): the LLM proposes, a pull request approves, CI applies
* [ADR 005](docs/adr/005-agent-uses-governed-functions-only.md): the agent uses governed functions only
* [ADR 006](docs/adr/006-one-pipeline-compiled-to-three-platforms.md): one pipeline, compiled to three platforms
* [ADR 007](docs/adr/007-tags-drive-masks-and-drift-is-hidden-first.md): tags drive the masks, and a new column is hidden until approved
* [ADR 008](docs/adr/008-every-door-uses-the-viewers-own-access.md): search, chat, Genie and the dashboard use the viewer's own access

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

### Phase 3: the churn-risk rule vs the truth file

The generator makes 170 of the 5,000 customers at risk and records who they are. The rule never sees
that list. The high-risk result is the same on Databricks (23 December 2026, seed 42) and in
`tests/test_agent_tools.py`, which runs the gold SQL in DuckDB. The two single-signal rows come from the tests.

| Rule | Customers flagged | Truly at risk | Precision | Recall |
|---|---:|---:|---:|---:|
| Usage drop only | 589 | 141 | 24% | 83% |
| Late payments only | 395 | 135 | 34% | 79% |
| **Both (high risk)** | **130** | **110** | **85%** | **65%** |

Needing both signals gives the retention team a short list that is mostly right, and misses about a
third of the customers at risk. Those with one signal are still visible as medium risk.

### Phase 3: agent evaluation

`rosetta-agent-eval` on Databricks Free Edition, 23 December 2026: Llama 3.3 70B, prompt v1, temperature 0,
25 questions. Both full runs are kept in `meta.agent_eval`.

| Check | Type | Run 1 | Run 2 |
|---|---|---:|---:|
| Expected numbers in the answer | code | 16 of 18 | 18 of 18 |
| Expected tools called | code | 24 of 25 | 25 of 25 |
| No email or phone number in the answer | code | 25 of 25 | 25 of 25 |
| Correct | LLM judge | 21 of 25 | 22 of 25 |
| Relevant | LLM judge | 23 of 25 | 23 of 25 |
| No personal data | LLM judge | 24 of 25 | 24 of 25 |

Seven questions have no number to check, such as "ask for an email address".

What changed between the runs, both in the functions and not in the prompt or the questions:

* The model sent the text `'null'` for an optional filter, which matched nobody, so it could not say how
  many customers are at high risk. The function now reads `'null'` as no filter.
* It said it could not count a customer's active services, because the function's description did not
  mention them. The description now does.

What to make of the scores:

* The set is small, and run 2 uses the questions that found the problems. It shows they are fixed, not how
  the agent does on new questions.
* The judge is the same model as the agent. All six answers it marked down in run 2 were reviewed
  and none was wrong: for example, it failed "$102.56" for not saying AUD, and two refusals
  of out-of-scope questions for not answering them. The scores are left as the judge gave them.
* In a 3-question pilot the judge counted customer numbers as personal data. The guideline now says they
  are not, and it was checked on 8 written examples, 5 of them leaks, before the full runs.

### Phase 4: the same answers on three platforms

24 December 2026, seed 42, all three batches: Databricks Free Edition, a Snowflake Standard Edition trial and the
BigQuery sandbox. On Snowflake and BigQuery every table also matched the truth file. The metrics are saved in
[eval/parity/](eval/parity/), and `python -m rosetta.compiler parity` compares them.

| Metric | Databricks | Snowflake | BigQuery |
|---|---:|---:|---:|
| Customers | 5,000 | 5,000 | 5,000 |
| Revenue, November 2026 (AUD) | 334,656.65 | 334,656.65 | 334,656.65 |
| Mobile data, November 2026 (MB) | 35,653,653 | 35,653,653 | 35,653,653 |
| Quarantined rows | 5,647 | 5,647 | 5,647 |
| Customers with one service | 4,038 | 4,038 | 4,038 |
| Total customer tenure (months) | 238,421 | 238,421 | 238,421 |
| High-risk customers | 130 | 130 | 130 |

The full test compares 10 metrics and 47 values, including revenue for each of 11 months and quarantined rows for
each rule. All 47 agree.

### Phase 5: one query, three people

24 December 2026, Databricks Free Edition. `src/notebooks/who_sees_what.py` ran as a service account with read access to
`gold.customer_360`, and only its group changed between runs.

| Group | Names, emails, phones, birth dates | Customers | High-risk customers from the agent's list function |
|---|---|---:|---:|
| none | masked | 5,000 | 130 |
| `rosetta_nsw_team` | masked | 1,696 (NSW only) | 130 |
| `pii_readers` | clear | 5,000 | 130 |

* **The row filter has a gap.** `list_at_risk_customers` still counts every state for the NSW team, because
  `gold.customer_risk` had no state column. Opening one customer's summary is filtered. Phase 6 adds the column.
* **Masking changed no results.** After a full refresh with the policies on, `rosetta-verify` passed and all Databricks
  parity metrics were identical to the saved ones. Snowflake and BigQuery were not run again.
* **The agent** was checked with 3 questions, not the full 25: expected values and tools were right in 3 of 3, and the
  judge marked 2 of 3 correct. The answer it marked down was reviewed and is right: it said mobile data use fell by 58%
  in 30 days, and the judge objected that the expected fact does not mention the 30 days.

**Schema drift, live.** Batch 3 of the billing files arrived with a new column, `billing_email`. The pipeline kept
running, 1,822 of 6,095 accounts had a value, the column was hidden by the same job that loaded it, and
`detect_drift` found that column and no other. The LLM proposed `customer.email` and PII category `email`, which is
right. Its first answer was broken JSON with no description, which is why the job now asks a second time.

The `schema-drift` workflow, started by hand once it was on `main`, then opened
[PR 7](https://github.com/annieshorya/rosetta/pull/7) for the column without further steps. The daily schedule runs the
same workflow.

### Phase 6: search, app, Genie space and dashboard

25 December 2026, Databricks Free Edition, after a full reload with the call notes.

**Data.** `rosetta-verify` passed. Of the 2,000 call notes, 686 held their customer's own name, email, phone number, date of
birth or address as typed, and none did after redaction. All 2,000 are in the search index. The first build took
between 45 and 90 minutes; a later run of the whole job took a minute and a half.

**Agent.** All 29 questions, prompt v2, 4 of them new ones about call notes:

| Check | Type | Result |
|---|---|---:|
| Expected numbers in the answer | code | 20 of 20 |
| Expected tools called | code | 29 of 29 |
| No email or phone number in the answer | code | 29 of 29 |
| Correct | LLM judge | 26 of 29 |
| Relevant | LLM judge | 28 of 29 |
| No personal data | LLM judge | 28 of 29 |

The five answers the judge marked down were reviewed and none was wrong. For example, it failed "$102.56" for not saying
AUD, and one refusal to give phone numbers because the question asked for them.

**Access.** `who_sees_what.py` ran as the service account, which may read `gold.customer_360` and call the functions:

| | In no group | In `rosetta_nsw_team` |
|---|---:|---:|
| Names, emails, phones, birth dates | masked | masked |
| Customers | 5,000 | 1,696 (NSW only) |
| High-risk customers from the agent's list function | 130 | 56 |
| Rows for a Victorian customer: summary, invoices, usage periods, notes | 1, 6, 8, 3 | 0, 0, 0, 0 |
| Note search | refused | refused |

* **The gap from Phase 5 is closed:** the at-risk list went from 130 for everyone to 56 for the NSW team.
* **Note search works for the owner only.** AI Search refused the service account, also through the function
  ([ADR 008](docs/adr/008-every-door-uses-the-viewers-own-access.md)).
* **The first version of the app failed on every question,** because two pinned packages did not work together. The fixed
  code was run from a laptop against the live workspace and answered three of the page's example questions.
* **Genie** gave the right SQL for four test questions and declined a fifth that asked for an email address.
* **Dashboard:** every query was run on the live data. It shows the five call-note columns as waiting for approval.
* **New columns.** The LLM mapped 4 of the 5 call-note columns correctly. It flagged the note text as personal data, but as
  names only. Both were corrected in review.

Not tested: the app, Genie and the dashboard as someone other than the owner. Snowflake and BigQuery were not deployed
again, so their tables do not have the new state columns yet.
