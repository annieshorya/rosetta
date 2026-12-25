# Databricks notebook source
# MAGIC %md
# MAGIC # The same queries, whoever runs them
# MAGIC
# MAGIC Shows what the identity running it can see: a pii_reader gets clear values, everyone else masked ones, and a
# MAGIC member of a filtered team only its own rows. Run it as different identities and compare the output
# MAGIC (README, Phases 5 and 6). It reads gold and the agent's functions, so that is all the identity needs access to.

# COMMAND ----------

import json
import re

dbutils.widgets.text("catalog", "rosetta")
dbutils.widgets.text("nsw_customer", "1561")
dbutils.widgets.text("other_customer", "223")  # lives in Victoria
catalog = dbutils.widgets.get("catalog").strip()
if not re.fullmatch(r"[A-Za-z0-9_]+", catalog):
    raise ValueError(f"Catalog name must be letters, digits or underscores, got {catalog!r}")
people = {name: int(dbutils.widgets.get(name)) for name in ("nsw_customer", "other_customer")}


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
def count_or_no_access(table, key):
    """An identity that may only use the functions has no grant on the tables behind them."""
    try:
        return rows(f"SELECT count(*) FROM {table} WHERE customer_key = {key}")[0][0]
    except Exception as err:
        if "INSUFFICIENT_PERMISSIONS" not in str(err):
            raise
        return "no access"


# Every way to reach a customer's rows. For the New South Wales team other_customer must give 0 everywhere, and the
# search may only return New South Wales customers.
for name, key in people.items():
    result[f"rows_for_{name}"] = {
        **{
            t: count_or_no_access(f"{catalog}.gold.{t}", key)
            for t in ("customer_360", "customer_risk", "invoice_history", "usage_daily", "call_notes")
        },
        **{
            f: rows(f"SELECT count(*) FROM {catalog}.ai.{f}({key})")[0][0]
            for f in ("get_customer_summary", "get_billing_history", "get_usage_trend", "get_call_notes")
        },
    }.items()
try:
    found = rows(
        f"SELECT customer_key, redacted_note FROM {catalog}.ai.search_call_notes('calls keep dropping at home', 10)"
    )
    keys = ", ".join(r[0] for r in found) or "NULL"
    result["search"] = found
    result["search_states"] = rows(f"SELECT DISTINCT state FROM {table} WHERE customer_key IN ({keys}) ORDER BY state")
except Exception as err:
    # AI Search checks the person asking, also inside a function, and only the owner may read the index (ADR 008).
    if "PERMISSION_DENIED" not in str(err):
        raise
    result["search"] = [["no access"]]
result = {name: [list(row) for row in value] for name, value in result.items()}
for name, value in result.items():
    print(name)
    for row in value:
        print("  ", row)
dbutils.notebook.exit(json.dumps(result))
