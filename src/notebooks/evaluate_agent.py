# Databricks notebook source
# MAGIC %md
# MAGIC # Ask the churn agent the evaluation questions and score its answers
# MAGIC
# MAGIC Second task of the `rosetta-agent-eval` job.
# MAGIC
# MAGIC 1. Builds the expected facts by querying gold, so they match the data that is loaded.
# MAGIC 2. Runs the LangGraph agent on each question. MLflow traces every model and tool call.
# MAGIC 3. Scores the answers with checks in plain code (right numbers, right tools, no contact details)
# MAGIC    and with LLM judges (correct, relevant, no personal data).
# MAGIC 4. Compares the high-risk rule with the customers the generator made at risk.
# MAGIC 5. Writes one summary row to `meta.agent_eval`.
# MAGIC
# MAGIC The judge is an LLM and can be wrong. By default it is the same model as the agent, so trust the
# MAGIC code checks first and read the judges' reasons in the MLflow run.
# MAGIC
# MAGIC The LangChain versions below are the set Databricks documents for Unity Catalog function tools.

# COMMAND ----------

# MAGIC %pip install -q -r ../agent/requirements.txt

# COMMAND ----------

dbutils.library.restartPython()

# COMMAND ----------

import json
import os
import re
import sys
from datetime import datetime, timezone

import mlflow
from databricks_langchain import ChatDatabricks, UCFunctionToolkit

sys.path.insert(0, os.path.abspath(".."))

from rosetta.agent.evaluate import build_dataset, build_scorers, load_questions, score_risk_rule
from rosetta.agent.graph import ask, build_agent, read_prompt
from rosetta.agent.tools import function_names
from rosetta.semantic.tables import ensure_meta_tables

# COMMAND ----------

DEFAULTS = {
    "catalog": "rosetta",
    "run_id": "manual",
    "agent_endpoint": "databricks-meta-llama-3-3-70b-instruct",
    "judge_endpoint": "databricks-meta-llama-3-3-70b-instruct",
    "prompt_version": "v2",
    "max_questions": "0",
}
params = {}
for name, default in DEFAULTS.items():
    dbutils.widgets.text(name, default)
    params[name] = dbutils.widgets.get(name).strip() or default
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", params[name]):
        raise ValueError(f"{name}: expected letters, digits, _, . or -, got {params[name]!r}")
catalog, run_id = params["catalog"], params["run_id"]
max_questions = int(params["max_questions"])

ensure_meta_tables(spark, catalog)
spark.sql(f"USE CATALOG {catalog}")  # the evaluation queries say gold.x

# COMMAND ----------

questions = load_questions(os.path.abspath("../../eval/agent_questions.yaml"))
if max_questions:
    # A pilot takes one question of each kind before a second of any, so it covers different paths.
    seen = {}
    for q in questions:
        q["_turn"] = seen[q["kind"]] = seen.get(q["kind"], 0) + 1
    questions = sorted(questions, key=lambda q: q.pop("_turn"))[:max_questions]
records = build_dataset(questions, lambda sql: [tuple(row) for row in spark.sql(sql).collect()])

# COMMAND ----------

mlflow.langchain.autolog()
agent = build_agent(
    ChatDatabricks(endpoint=params["agent_endpoint"], temperature=0),
    UCFunctionToolkit(function_names=function_names(catalog)).tools,
    read_prompt(os.path.abspath("../../semantic"), params["prompt_version"]),
)


def predict(question):
    return ask(agent, question)


judge = f"databricks:/{params['judge_endpoint']}"
result = mlflow.genai.evaluate(data=records, predict_fn=predict, scorers=build_scorers(judge))

# COMMAND ----------

with open(f"/Volumes/{catalog}/landing/raw_files/_meta/truth.json", encoding="utf-8") as handle:
    truth = set(json.load(handle)["services"]["at_risk_customer_keys"])
high = spark.sql("SELECT customer_key FROM gold.customer_risk WHERE risk_band = 'high'").collect()
flagged = {r.customer_key for r in high}
risk = score_risk_rule(flagged, truth)
print("High-risk rule against the truth file:", risk)

# COMMAND ----------

metrics = {name.removesuffix("/mean"): float(value) for name, value in result.metrics.items() if name.endswith("/mean")}
# An answer a scorer could not judge is missing from its average, so report how many it did score.
frame = result.result_df
scored = {name: int(frame[f"{name}/value"].notna().sum()) for name in metrics if f"{name}/value" in frame}
for name, value in sorted(metrics.items()):
    print(f"{name:24} {value:6.1%}  of {scored.get(name, 0)} scored ({len(records)} questions)")

row = (
    run_id, result.run_id, params["agent_endpoint"], params["judge_endpoint"], params["prompt_version"],
    len(records), metrics, scored, risk["precision"], risk["recall"], datetime.now(timezone.utc),
)
spark.sql(f"DELETE FROM {catalog}.meta.agent_eval WHERE run_id = '{run_id}'")
spark.createDataFrame([row], spark.table(f"{catalog}.meta.agent_eval").schema).write.mode("append").saveAsTable(
    f"{catalog}.meta.agent_eval"
)
if not metrics:
    raise RuntimeError("No scorer returned a result. Open the MLflow run to see the errors.")
dbutils.notebook.exit(json.dumps({"questions": len(records), "metrics": metrics, "scored": scored, "risk": risk}))
