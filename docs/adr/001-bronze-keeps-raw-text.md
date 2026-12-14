# ADR 001: Bronze keeps every column as text

**Status:** accepted (Phase 1)

## Context

The sources disagree on types: `opened` is sometimes epoch milliseconds and sometimes a date string,
`paid_flag` is `Y`/`N` or a JSON boolean, `event_ts` is a number or an ISO string. If bronze infers
types, one unexpected value can fail a load or turn silently into NULL before anyone sees it.

## Decision

Bronze streaming tables read every column as a string (`read_files(..., inferColumnTypes => false)`)
and add `_source_file` and `_ingested_at`. All parsing happens in `silver.*_conformed` with `try_`
functions, where a value that cannot be parsed becomes NULL and is then caught by an expectation.

## Consequences

* A malformed file never blocks ingestion, and bronze is a faithful copy of what arrived.
* Silver carries the parsing logic, so it is longer, but every rule is in one place and testable.
* The same pattern is used in the NSW fuel-price Snowflake warehouse (raw text tables, typed staging).
