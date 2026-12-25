# ADR 004: The LLM proposes, a pull request approves, CI applies

**Status:** accepted (Phase 2)

## Context

The raw tables hold personal data (names, emails, phone numbers, dates of birth, addresses) that
nobody has labelled, and their columns use each source system's own names (`cust_id`, `client_ref`,
`msisdn`). Labelling 33 columns by hand is easy; labelling hundreds across many sources is the real
problem, and that is where an LLM helps. But an LLM can be wrong, and in a regulated business a named
person has to be accountable for every personal-data classification.

## Decision

1. **Profile without values.** A PySpark job records statistics and value *shapes* for each bronze
   column (`Priya.Nair@Example.com` becomes `Aaaaa.Aaaa@Aaaaaaa.aaa`). Prompts are built from the
   profile only, and `build_prompt` refuses any profile containing characters other than shapes.
   A unit test builds every prompt from generated data and fails if a raw personal value appears.
2. **Propose with a workspace-hosted model.** `ai_query` calls a Databricks-hosted model
   (Llama 3.3 70B by default) with temperature 0 and structured output: target attribute, description,
   PII category, confidence, rationale. Data never leaves the workspace, and no external API key is
   needed. Proposals, prompts and raw responses are kept in `meta.mapping_proposals`.
3. **Approve in Git.** `python -m rosetta.semantic export` writes the proposals to
   `semantic/mappings.yaml` on a new branch and opens a pull request. Low-confidence or malformed
   answers are listed at the top under "Needs attention". Each mapping keeps the model's original
   answer under `proposed`, so changes made in review can be counted.
4. **Decide PII once, at the source.** A silver or gold column's PII category comes from the approved
   mapping of the source column that feeds it. `model.yaml` sets PII only for keys and derived columns.
   Validation fails if the two disagree, or if two sources feeding one attribute disagree.
5. **Apply declaratively.** On merge, the deploy workflow runs `apply_metadata`, which compares the
   YAML with `information_schema` and changes only what differs. Column comments use
   `COMMENT ON COLUMN`, which works on streaming tables and materialized views. `ALTER TABLE ...
   ALTER COLUMN ... COMMENT` fails on materialized views. Tags use `ALTER <object type> ... SET TAGS`.
   Only Rosetta's own tag keys (`pii`, `pii_category`, `entity`, `source_system`, `approved_in`) are
   ever set or removed. Every change is written to `meta.audit_log` with the PR number, Git SHA and actor.
6. **Measure.** The raw proposals of every run are scored against a hand-labelled answer key
   (`eval/mapping_answer_key.yaml`). Results go to `meta.proposal_eval` and into the PR description.
   PII recall matters more than precision.

## Checked at build time (December 2026, Free Edition)

* Comments and tags set on pipeline-managed streaming tables and materialized views survive a full
  pipeline refresh, so they do not have to be re-applied after every run.
* `COMMENT ON COLUMN ... IS NULL` succeeds but does not clear a comment; an empty string does.
* Serverless notebooks have PyYAML 6.0 but pydantic 1.10, while a laptop or CI installs pydantic 2.
  The spec planned a pydantic schema; the model is validated in plain Python instead, so the same
  checks run unchanged in all three places.
* Llama 3.3 70B returned every field of the structured answer; Llama 4 Maverick skipped some.

## Consequences

* Nothing reaches Unity Catalog without a merged pull request, and the PR history shows who approved what.
* Workspaces on Free Edition cannot reach GitHub, so opening the pull request runs outside Databricks
  (laptop or GitHub Actions) and reads proposals through the SQL Statement API.
* GitHub holds the `ci` run on a pull request opened by GitHub Actions with its own token, until someone
  approves the run on the pull request page. The exporter also validates the model itself and lists any problems
  at the top of the description.
* `main` is protected and requires the `test` check (the job in the `ci` workflow), so GitHub blocks
  the merge of an invalid mapping. An administrator can still override that. The apply job is the
  backstop: it loads and validates the model before changing anything, so an invalid mapping never
  reaches Unity Catalog.
* `mappings.yaml` is data under review and may be invalid on purpose in an open proposals PR. Unit
  tests therefore load `model.yaml` alone; only the `validate` step checks the mappings.
* The answer key is a set of judgement calls (for example, suburb and postcode count as address);
  they are written down in the file so the score can be argued with.
