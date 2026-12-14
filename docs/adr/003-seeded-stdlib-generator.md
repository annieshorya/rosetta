# ADR 003: A seeded, standard-library-only generator

**Status:** accepted (Phase 1)

## Context

The same data has to land on Databricks now and on Snowflake and BigQuery in Phase 4, and the
parity test compares results across platforms. The generator runs on a Windows laptop (Python 3.14),
in GitHub Actions (Python 3.11) and in a Databricks serverless notebook (whatever Python it has).

## Decision

* Use only the Python standard library. No Faker: its output changes between versions, and
  serverless notebooks would need it installed.
* Draw all randomness from `random.Random.random()`, the one sequence Python guarantees to stay
  the same for a given seed across versions. Choices, integers, samples and UUIDs are built on it
  (`Rng` in `build.py`).
* Give each part of the data its own random stream (`people`, `services`, `crm`, `invoices`, ...),
  so adding a feed later does not change the existing ones.
* Write files with LF line endings and fixed field order, and record a SHA-256 per file in
  `_meta/manifest.json`.
* Write a truth file of every injected problem, so tests and `rosetta-verify` can check exact counts.

## Consequences

* Same seed, same bytes, on every machine; `tests/test_generator.py` checks it.
* The reference lists (names, suburbs) are small and hand-written, which is enough for this purpose.
* The writer refuses to replace a landed file with different content, because Auto Loader would
  not pick up the change. Changing the seed means resetting the landing folder and fully
  refreshing the pipeline.
