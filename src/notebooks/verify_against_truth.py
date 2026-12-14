# Databricks notebook source
# MAGIC %md
# MAGIC # Verify the pipeline against the generator's truth file
# MAGIC
# MAGIC The generator records exactly what it injected (duplicates, bad rows, orphans) in
# MAGIC `_meta/truth.json`. This notebook checks that the pipeline found all of it:
# MAGIC
# MAGIC * every landed row reached bronze
# MAGIC * silver has exactly the real records, and gold has one row per real customer
# MAGIC * each quarantine rule caught exactly the rows injected for it
# MAGIC * nothing disappeared: for each entity, conformed rows = silver rows + quarantine rows
# MAGIC
# MAGIC It also creates `meta.dq_results`, a view of expectation results from the pipeline event log.
# MAGIC Run it after loading **all** batches. The job fails if any check fails.

# COMMAND ----------

import json
import re

dbutils.widgets.text("catalog", "rosetta")
catalog = dbutils.widgets.get("catalog").strip()
if not re.fullmatch(r"[A-Za-z0-9_]+", catalog):
    raise ValueError(f"Catalog name must be letters, digits or underscores, got {catalog!r}")

with open(f"/Volumes/{catalog}/landing/raw_files/_meta/truth.json", encoding="utf-8") as handle:
    truth = json.load(handle)
expected = truth["expected"]

checks = []


def check(name, actual, wanted):
    checks.append((name, int(actual), int(wanted), int(actual) == int(wanted)))


def rows(table):
    return spark.table(f"{catalog}.{table}").count()


# COMMAND ----------

for table, wanted in expected["bronze_rows"].items():
    check(f"bronze.{table} rows", rows(f"bronze.{table}"), wanted)

for table, wanted in expected["silver_rows"].items():
    check(f"silver.{table} rows", rows(f"silver.{table}"), wanted)

check("gold.customer_360 rows", rows("gold.customer_360"), expected["gold_rows"]["customer_360"])

quarantine_counts = {
    f"{r.entity}:{r.rule}": r.n
    for r in spark.sql(
        f"""
        SELECT entity, rule, count(*) AS n
        FROM {catalog}.silver.quarantine
        LATERAL VIEW explode(split(failed_rules, ',')) r AS rule
        GROUP BY entity, rule
        """
    ).collect()
}
wanted_quarantine = expected["quarantine_rows_by_rule"]
for key in sorted(set(wanted_quarantine) | set(quarantine_counts)):
    check(f"quarantine {key}", quarantine_counts.get(key, 0), wanted_quarantine.get(key, 0))

quarantined_by_entity = {
    r.entity: r.n
    for r in spark.sql(f"SELECT entity, count(*) AS n FROM {catalog}.silver.quarantine GROUP BY entity").collect()
}
for entity, conformed, final in [
    ("customer", "customer_conformed", "customer"),
    ("invoice", "invoice_conformed", "invoice"),
    ("usage_event", "usage_event_conformed", "usage_event"),
]:
    check(
        f"{entity}: silver + quarantine = conformed",
        rows(f"silver.{final}") + quarantined_by_entity.get(entity, 0),
        rows(f"silver.{conformed}"),
    )

# COMMAND ----------

# Expectation results from the pipeline event log, as a view for the README and the dashboard.
try:
    spark.sql(
        f"""
        CREATE OR REPLACE VIEW {catalog}.meta.dq_results
        COMMENT 'Data-quality expectation results per pipeline update, from the rosetta-medallion event log.'
        AS SELECT
          timestamp,
          origin.update_id AS update_id,
          e.dataset,
          e.name AS expectation,
          e.passed_records,
          e.failed_records
        FROM event_log(TABLE({catalog}.silver.customer))
        LATERAL VIEW explode(from_json(
          details:flow_progress.data_quality.expectations,
          'array<struct<name:string,dataset:string,passed_records:bigint,failed_records:bigint>>'
        )) x AS e
        WHERE event_type = 'flow_progress'
          AND details:flow_progress.data_quality.expectations IS NOT NULL
        """
    )
    display(
        spark.sql(
            f"""
            SELECT dataset, expectation, passed_records, failed_records
            FROM {catalog}.meta.dq_results
            WHERE update_id = (SELECT max_by(update_id, timestamp) FROM {catalog}.meta.dq_results)
            ORDER BY dataset, expectation
            """
        )
    )
except Exception as err:  # the event log view is a convenience; the checks above are what matter
    print(f"Could not create meta.dq_results from the event log: {err}")

# COMMAND ----------

result = spark.createDataFrame(checks, "check string, actual long, expected long, passed boolean")
display(result)

failed = [c for c in checks if not c[3]]
if failed:
    lines = "\n".join(f"  {name}: got {actual:,}, expected {wanted:,}" for name, actual, wanted, _ in failed)
    raise AssertionError(f"{len(failed)} of {len(checks)} checks failed:\n{lines}")
print(f"All {len(checks)} checks passed.")
