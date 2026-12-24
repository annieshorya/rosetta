# Databricks notebook source
# MAGIC %md
# MAGIC # Ask the LLM to propose a mapping, description and PII category for each column
# MAGIC
# MAGIC Second task of the `rosetta-profile-and-propose` job. Builds one prompt per profiled column
# MAGIC (template in `semantic/prompts/`), calls a workspace-hosted model with `ai_query` and
# MAGIC structured output (`src/metadata/propose.sql`), and stores each answer in
# MAGIC `meta.mapping_proposals` with the prompt, the raw response, the model and the prompt version.
# MAGIC
# MAGIC Nothing is applied to Unity Catalog here. Proposals become a pull request; only a merged pull
# MAGIC request changes tags and comments.

# COMMAND ----------

import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(".."))

from rosetta.semantic import load
from rosetta.semantic.prompt import build_prompt, read_template
from rosetta.semantic.proposals import ASK_AGAIN, RESPONSE_FORMAT, better_answer, parse_response
from rosetta.semantic.tables import ensure_meta_tables

# COMMAND ----------

dbutils.widgets.text("catalog", "rosetta")
dbutils.widgets.text("run_id", "manual")
dbutils.widgets.text("llm_endpoint", "databricks-meta-llama-3-3-70b-instruct")
dbutils.widgets.text("prompt_version", "v1")
dbutils.widgets.text("scope", "all")  # unmapped in the detect_drift job
catalog = dbutils.widgets.get("catalog").strip()
run_id = dbutils.widgets.get("run_id").strip() or "manual"
endpoint = dbutils.widgets.get("llm_endpoint").strip()
prompt_version = dbutils.widgets.get("prompt_version").strip()
scope = dbutils.widgets.get("scope").strip()
for value in (catalog, run_id, endpoint, prompt_version):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise ValueError(f"Expected letters, digits, _, . or -, got {value!r}")

semantic_dir = os.path.abspath("../../semantic")
model = load(semantic_dir)
template = read_template(semantic_dir, prompt_version)
ensure_meta_tables(spark, catalog)

# COMMAND ----------

profiles = spark.sql(f"SELECT * FROM {catalog}.meta.column_profile WHERE run_id = '{run_id}'").collect()
if not profiles:
    raise RuntimeError(f"No profiles for run {run_id}. Run the profile task first.")

requests = []
for r in profiles:
    profile = r.asDict(recursive=True)
    profile["top_patterns"] = [{"pattern": p["pattern"], "pct": p["pct"]} for p in profile["top_patterns"]]
    prompt = build_prompt(template, model, r.table_name, r.column_name, profile)
    requests.append((run_id, r.table_name, r.column_name, prompt))

request_schema = "run_id STRING, table_name STRING, column_name STRING, prompt STRING"
with open(os.path.abspath("../metadata/propose.sql"), encoding="utf-8") as handle:
    sql = handle.read().format(endpoint=endpoint, response_format=RESPONSE_FORMAT)


def ask(batch):
    spark.createDataFrame(batch, request_schema).createOrReplaceTempView("proposal_requests")
    return spark.sql(sql).collect()


def raw_answer(a):
    return a.response if isinstance(a.response, str) or a.response is None else json.dumps(a.response.asDict(True))


answers = ask(requests)

# COMMAND ----------

targets = set(model.targets())
now = datetime.now(timezone.utc)
rows = []
parsed = {
    (a.table_name, a.column_name): (a.prompt, raw_answer(a), parse_response(raw_answer(a), targets)) for a in answers
}

# A drift pull request should be ready to review, so an incomplete answer is asked for once more. The full run
# keeps the first answer, because meta.proposal_eval scores the model as it is.
if scope == "unmapped":
    again = [(run_id, t, c, prompt + ASK_AGAIN) for (t, c), (prompt, _, p) in parsed.items() if p["problems"]]
    for a in ask(again) if again else []:
        key = (a.table_name, a.column_name)
        first = parsed[key][2]
        best = better_answer(first, parse_response(raw_answer(a), targets))
        if best is not first:
            parsed[key] = (a.prompt, raw_answer(a), best)

for (table_name, column_name), (prompt, raw, p) in parsed.items():
    rows.append(
        (
            run_id, table_name, column_name,
            p["target"], p["target_raw"], p["description"], p["pii_category"],
            p["confidence"], p["rationale"], p["problems"],
            endpoint, prompt_version, prompt, raw, now,
        )
    )

schema = spark.table(f"{catalog}.meta.mapping_proposals").schema
spark.sql(f"DELETE FROM {catalog}.meta.mapping_proposals WHERE run_id = '{run_id}'")
spark.createDataFrame(rows, schema).write.mode("append").saveAsTable(f"{catalog}.meta.mapping_proposals")

actor = spark.sql("SELECT current_user() AS u").first().u
audit = [(
    f"propose-{run_id}", "propose_run", f"{catalog}.meta.mapping_proposals", None,
    json.dumps({"run_id": run_id, "model": endpoint, "prompt": prompt_version, "columns": len(rows)}),
    None, None, actor, run_id, now,
)]
spark.createDataFrame(audit, spark.table(f"{catalog}.meta.audit_log").schema).write.mode("append").saveAsTable(
    f"{catalog}.meta.audit_log"
)

display(
    spark.sql(
        f"""
        SELECT table_name, column_name, target, pii_category, confidence, rationale, problems
        FROM {catalog}.meta.mapping_proposals WHERE run_id = '{run_id}' ORDER BY table_name, column_name
        """
    )
)
print(f"{len(rows)} proposals from {endpoint} (prompt {prompt_version}) for run {run_id}")
