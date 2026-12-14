# ADR 002: Drop, fail or warn, and a quarantine for every drop

**Status:** accepted (Phase 1)

## Context

Lakeflow expectations have three actions. `DROP ROW` removes a failing row from the target table
but keeps it nowhere, so data loss is only visible as a count in the event log.

## Decision

* **Drop** rows whose data is bad (missing ids, impossible values, orphan invoices).
* **Fail** the update when the pipeline's own logic is wrong: a duplicate `customer_key` after
  de-duplication means the de-duplication is broken, so `customer_key_unique` stops the update.
* **Warn** on values that are suspicious but still describe a real record (malformed email,
  non-AUD currency, unknown event type). The row is kept and the failure is counted.
* Every entity is first built as a `*_conformed` view with nothing removed. `silver.quarantine`
  selects the rows that break a drop rule from the same view, with the rule names in `failed_rules`,
  plus customer duplicates as `duplicate`.
* Drop rules are written so they never evaluate to NULL, and the quarantine uses the same
  expression text. `tests/test_pipeline_sql.py` fails if the two drift apart.

## Consequences

* For each entity, conformed rows = silver rows + quarantine rows. `rosetta-verify` checks this.
* Every rejected row can be inspected with its reason (`record` holds the row as JSON).
* The conditions exist twice (expectation and quarantine). The test keeps them in step.
