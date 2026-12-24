# Databricks notebook source
# MAGIC %md
# MAGIC # The same queries, whoever runs them
# MAGIC
# MAGIC Shows what the identity running it can see: a pii_reader gets clear values, everyone else masked ones, and a
# MAGIC member of a filtered team only its own rows. Run it as different identities and compare the output
# MAGIC (README, Phase 5). It reads gold and the agent's functions, so that is all the identity needs access to.

# COMMAND ----------

import json
import re

dbutils.widgets.text("catalog", "rosetta")
catalog = dbutils.widgets.get("catalog").strip()
if not re.fullmatch(r"[A-Za-z0-9_]+", catalog):
    raise ValueError(f"Catalog name must be letters, digits or underscores, got {catalog!r}")


def rows(sql):
    return [[None if v is None else str(v) for v in r] for r in spark.sql(sql).collect()]


# COMMAND ----------

table = f"{catalog}.gold.customer_360"
result = {
    "customers": rows(
        f"SELECT customer_key, first_name, last_name, email, mobile, date_of_birth, state FROM {table} "
        "WHERE state IN ('NSW', 'VIC') ORDER BY customer_key LIMIT 4"
    ),
    "customers_per_state": rows(f"SELECT state, count(*) FROM {table} GROUP BY state ORDER BY state"),
    # The totals must be the same for every identity that is not filtered: masking hides values, not rows.
    "totals": rows(f"SELECT count(*), sum(billed_6m_aud), sum(late_payments_6m) FROM {table}"),
    "agent_at_risk": rows(
        f"SELECT customer_key, total_matching FROM {catalog}.ai.list_at_risk_customers(max_rows => 3)"
    ),
}
for name, value in result.items():
    print(name)
    for row in value:
        print("  ", row)
dbutils.notebook.exit(json.dumps(result))
