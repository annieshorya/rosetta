# Databricks notebook source
# MAGIC %md
# MAGIC # Compare the bronze tables with the approved mappings
# MAGIC
# MAGIC Part of the `rosetta-detect-drift` job. Finds columns a source has added, columns that have disappeared, and
# MAGIC fields Auto Loader could only keep in `_rescued_data`. It reads names only, never values. The result goes to
# MAGIC `meta.schema_drift`, and the number of new columns to the next task, which asks the LLM for proposals only
# MAGIC if there are any. `python -m rosetta.semantic export --drift` then opens the pull request, from GitHub Actions,
# MAGIC because a Free Edition workspace cannot reach GitHub.

# COMMAND ----------

import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(".."))

from rosetta.semantic import load
from rosetta.semantic.drift import NEW, NONE, find_drift
from rosetta.semantic.tables import ensure_meta_tables

dbutils.widgets.text("catalog", "rosetta")
dbutils.widgets.text("run_id", "manual")
catalog = dbutils.widgets.get("catalog").strip()
run_id = dbutils.widgets.get("run_id").strip() or "manual"
for value in (catalog, run_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError(f"Expected letters, digits, _ or -, got {value!r}")

model = load(os.path.abspath("../../semantic"))
ensure_meta_tables(spark, catalog)

# COMMAND ----------

tables, rescued = {}, {}
for table in model.sources:
    tables[table] = spark.table(f"{catalog}.{table}").columns
    if "_rescued_data" in tables[table]:
        keys = spark.sql(
            f"""
            SELECT DISTINCT explode(json_object_keys(_rescued_data)) AS field
            FROM {catalog}.{table} WHERE _rescued_data IS NOT NULL
            """
        ).collect()
        rescued[table] = {r.field for r in keys} - {"_file_path"}

found = find_drift(model, tables, rescued)
new = [d for d in found if d.kind == NEW]

# COMMAND ----------

now = datetime.now(timezone.utc)
rows = [(run_id, d.table, d.column, d.kind, now) for d in found] or [(run_id, None, None, NONE, now)]
schema = spark.table(f"{catalog}.meta.schema_drift").schema
spark.sql(f"DELETE FROM {catalog}.meta.schema_drift WHERE run_id = '{run_id}'")
spark.createDataFrame(rows, schema).write.mode("append").saveAsTable(f"{catalog}.meta.schema_drift")

for d in found:
    print(f"{d.kind:<15} {d.table}.{d.column}")
print(f"{len(found)} differences, {len(new)} new columns")
dbutils.jobs.taskValues.set("new_columns", len(new))
dbutils.notebook.exit(json.dumps({"differences": len(found), "new_columns": [f"{d.table}.{d.column}" for d in new]}))
