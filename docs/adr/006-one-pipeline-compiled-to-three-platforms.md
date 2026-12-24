# ADR 006: One pipeline, compiled to three platforms

**Status:** accepted (Phase 4)

## Context

The same customer model has to run on Snowflake and BigQuery. Writing it again for each platform gives three
copies of every rule, and nothing that notices when one of them changes.

## Decision

* The Lakeflow SQL in `src/pipelines/` is the input to the compiler. The spec planned Jinja templates that
  would render it from YAML, but the Databricks SQL already exists, is tested and runs. A template would have
  been a second copy of it.
* sqlglot translates the SQL. `rosetta/compiler/dialects.py` rewrites what sqlglot gets wrong or leaves as it
  is. Examples: Databricks' `concat_ws` skips NULLs and Snowflake's returns NULL. Snowflake's `ADD_MONTHS` moves
  30 November back six months to 31 May, while Databricks gives 30 May. BigQuery has no `MONTHS_BETWEEN`.
* sqlglot passes a function it does not know straight through. The compiler therefore checks every function in
  its output against a list of functions known to exist on that platform, and stops the build otherwise.
* The generated SQL is committed in `generated/`, so a reviewer can read what will run. CI fails when it is
  out of date.
* Expectations that drop rows become a `WHERE` clause. Those that warn or fail are counted in
  `silver.rule_results`, because neither platform has Lakeflow's expectations.
* Tables are rebuilt with `CREATE OR REPLACE TABLE ... AS`. The spec suggested Snowflake dynamic tables, but the
  data arrives in one load, so there is nothing to refresh, and an idle dynamic table can still use trial credit.
  The BigQuery sandbox allows no `INSERT` or `MERGE`, and this needs neither.
* Descriptions and PII categories come from the approved semantic model on every platform. In Snowflake the
  masking policies are attached to the `pii_category` tag, so tagging a column is what masks it. That needs Enterprise
  Edition; on Standard Edition `protect --tags-only` tags the columns without masking them. In BigQuery the
  category is written in the column description. Policy tags are left out.

## Consequences

* Parity is checked in two ways: each platform against the generator's truth file when it is deployed, and all
  platforms against Databricks with `python -m rosetta.compiler parity`.
* Sums of floating-point usage may differ in the last digits, because each engine adds rows in its own order.
  The parity test allows one part in a billion there, and nothing anywhere else.
* The unit tests run the generated SQL in DuckDB. That checks the logic, not that Snowflake or BigQuery accept
  the syntax. Only a real deploy does that.
* A new Databricks function in the pipeline needs an entry in the compiler before CI passes.
