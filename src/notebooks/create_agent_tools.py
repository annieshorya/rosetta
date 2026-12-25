# Databricks notebook source
# MAGIC %md
# MAGIC # Create the churn agent's Unity Catalog functions
# MAGIC
# MAGIC Part of the `rosetta-search-index` and `rosetta-agent-eval` jobs. Creates the SQL functions in
# MAGIC `src/agent/tools.sql` in the `ai` schema. They read gold tables only and return no contact details, and they are
# MAGIC the only tools the agent gets (ADR 005). Safe to re-run: every function is `CREATE OR REPLACE`.

# COMMAND ----------

import os
import re
import sys

sys.path.insert(0, os.path.abspath(".."))

from rosetta.agent.tools import SEARCH_INDEX, TOOL_NAMES, render_functions

dbutils.widgets.text("catalog", "rosetta")
catalog = dbutils.widgets.get("catalog").strip()
if not re.fullmatch(r"[A-Za-z0-9_]+", catalog):
    raise ValueError(f"Catalog name must be letters, digits or underscores, got {catalog!r}")

NEEDED = ("customer_risk", "invoice_history", "call_notes")
missing = [t for t in NEEDED if not spark.catalog.tableExists(f"{catalog}.gold.{t}")]
if missing:
    raise RuntimeError(f"Missing gold tables: {', '.join(missing)}. Refresh the rosetta-medallion pipeline first.")
# Not tableExists: it opens the table, and Spark cannot open a search index.
if spark.sql(f"SHOW TABLES IN {catalog}.ai LIKE '{SEARCH_INDEX}'").count() == 0:
    raise RuntimeError("The AI Search index does not exist yet. Run the rosetta-search-index job first.")

# COMMAND ----------

with open(os.path.abspath("../agent/tools.sql"), encoding="utf-8") as handle:
    statements = render_functions(handle.read(), catalog)
for name in TOOL_NAMES:
    spark.sql(statements[name])
    print(f"created {catalog}.ai.{name}")

# COMMAND ----------

# Call each one, so a mistake shows up here and not as a confused answer from the agent.
listed = spark.sql(f"SELECT * FROM {catalog}.ai.list_at_risk_customers(max_rows => 5)")
display(listed)
customer = listed.first().customer_key
noted = spark.table(f"{catalog}.gold.call_notes").first().customer_key
for call in (
    f"get_customer_summary({customer})",
    f"get_billing_history({customer}, 3)",
    f"get_usage_trend({customer}, 4)",
    f"get_call_notes({noted})",
    "search_call_notes('calls keep dropping at home')",
):
    result = spark.sql(f"SELECT * FROM {catalog}.ai.{call}")
    display(result)
    if result.count() == 0:
        raise AssertionError(f"{call} returned no rows for a customer that exists")
