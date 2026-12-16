# Databricks notebook source
# MAGIC %md
# MAGIC # Score the proposals against the answer key
# MAGIC
# MAGIC Last task of the `rosetta-profile-and-propose` job. Compares the raw proposals of this run
# MAGIC (before any human review) with the hand-labelled `eval/mapping_answer_key.yaml` and writes
# MAGIC mapping accuracy, PII recall and precision to `meta.proposal_eval`.

# COMMAND ----------

import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(".."))

from rosetta.semantic.evaluate import load_answer_key, score, summary_lines
from rosetta.semantic.tables import ensure_meta_tables

# COMMAND ----------

dbutils.widgets.text("catalog", "rosetta")
dbutils.widgets.text("run_id", "manual")
catalog = dbutils.widgets.get("catalog").strip()
run_id = dbutils.widgets.get("run_id").strip() or "manual"
for value in (catalog, run_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError(f"Expected letters, digits, _ or -, got {value!r}")
ensure_meta_tables(spark, catalog)

rows = spark.sql(f"SELECT * FROM {catalog}.meta.mapping_proposals WHERE run_id = '{run_id}'").collect()
if not rows:
    raise RuntimeError(f"No proposals for run {run_id}.")
proposals = [
    {"table": r.table_name, "column": r.column_name, "target": r.target,
     "pii_category": r.pii_category, "confidence": r.confidence}
    for r in rows
]
result = score(proposals, load_answer_key(os.path.abspath("../../eval/mapping_answer_key.yaml")))

# COMMAND ----------

record = (
    run_id, rows[0].model, rows[0].prompt_version,
    result["columns"], result["mapping_correct"], result["mapping_accuracy"],
    result["pii_columns"], result["pii_flagged"], result["pii_recall"],
    result["pii_category_correct"], result["pii_category_accuracy"],
    result["false_pii"], result["pii_precision"], result["low_confidence"],
    json.dumps(result["details"]), datetime.now(timezone.utc),
)
spark.sql(f"DELETE FROM {catalog}.meta.proposal_eval WHERE run_id = '{run_id}'")
spark.createDataFrame([record], spark.table(f"{catalog}.meta.proposal_eval").schema).write.mode("append").saveAsTable(
    f"{catalog}.meta.proposal_eval"
)

print("\n".join(summary_lines(result)))
wrong = [d for d in result["details"] if not d["mapping_correct"] or d["proposed_pii"] != d["expected_pii"]]
if wrong:
    display(spark.createDataFrame([{k: str(v) for k, v in d.items()} for d in wrong]))
dbutils.notebook.exit(json.dumps({k: v for k, v in result.items() if k != "details"}))
