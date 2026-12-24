# Databricks notebook source
# MAGIC %md
# MAGIC # Create the policies that mask personal data and filter rows
# MAGIC
# MAGIC First task of the `rosetta-apply-metadata` job. From `semantic/access.yaml` it creates the governed tags,
# MAGIC the two functions in `governance` and one policy per PII category, all on the catalog. The next task tags the
# MAGIC columns, and a tagged column is masked from then on. A second run changes nothing. Changes are written to
# MAGIC `meta.audit_log`.
# MAGIC
# MAGIC The identity running this job is exempt from every policy, because it also refreshes the pipeline: if it saw
# MAGIC masked values, they would be stored in silver and gold (ADR 007).

# COMMAND ----------

import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(".."))

from rosetta.semantic import load
from rosetta.semantic.apply import quote_identifier, quote_string
from rosetta.semantic.protect import (
    apply_policies,
    current_fingerprints,
    functions,
    governed_tags,
    load_access,
    policies,
)
from rosetta.semantic.tables import ensure_meta_tables

# COMMAND ----------

for name, default in (("catalog", "rosetta"), ("pr", ""), ("git_sha", ""), ("actor", ""), ("dry_run", "false")):
    dbutils.widgets.text(name, default)
catalog = dbutils.widgets.get("catalog").strip()
pr = dbutils.widgets.get("pr").strip().lstrip("#")
git_sha = dbutils.widgets.get("git_sha").strip()
dry_run = dbutils.widgets.get("dry_run").strip().lower() == "true"
if not re.fullmatch(r"[A-Za-z0-9_]+", catalog):
    raise ValueError(f"Catalog name must be letters, digits or underscores, got {catalog!r}")
if pr and not pr.isdigit():
    raise ValueError(f"pr must be a pull request number, got {pr!r}")
owner = spark.sql("SELECT current_user() AS u").first().u
actor = dbutils.widgets.get("actor").strip() or owner
run_id = str(uuid.uuid4())

semantic_dir = os.path.abspath("../../semantic")
access = load_access(semantic_dir, load(semantic_dir))
ensure_meta_tables(spark, catalog)


def run(sql):
    print(sql + "\n")
    if not dry_run:
        spark.sql(sql).collect()


def run_policy(sql):
    """Databricks takes up to a few minutes to let policies use a governed tag that was only just created."""
    for wait in (15, 15, 30, 30, 60, 60, None):
        try:
            return run(sql)
        except Exception as err:
            if "Unknown tag policy key" not in str(err) or wait is None:
                raise
            print(f"The governed tag is not visible to policies yet; trying again in {wait} seconds")
            time.sleep(wait)


changes = []

# COMMAND ----------

# Governed tags. Creating one takes over the assignments that already exist with that name.
existing = {r[0] for r in spark.sql("SHOW GOVERNED TAGS").collect()}
for tag, (description, values) in governed_tags(access).items():
    listed = ", ".join(quote_string(v) for v in values)
    if tag not in existing:
        run(f"CREATE GOVERNED TAG {quote_identifier(tag)} DESCRIPTION {quote_string(description)} VALUES ({listed})")
        changes.append(("create_governed_tag", tag, None, list(values)))
        continue
    info = {r[0]: r[1] for r in spark.sql(f"DESCRIBE GOVERNED TAG {quote_identifier(tag)}").collect()}
    have = [v.strip() for v in (info.get("Values") or "").split(",") if v.strip()]
    if set(have) != set(values):
        run(f"ALTER GOVERNED TAG {quote_identifier(tag)} SET VALUES ({listed})")
        changes.append(("alter_governed_tag", tag, have, list(values)))

# COMMAND ----------

run(f"CREATE SCHEMA IF NOT EXISTS {catalog}.governance COMMENT 'Functions behind the masks and row filters'")
with open(os.path.abspath("../governance/functions.sql"), encoding="utf-8") as handle:
    for statement in functions(handle.read(), catalog):
        run(statement)

# COMMAND ----------

have = current_fingerprints([r.asDict() for r in spark.sql(f"SHOW POLICIES ON CATALOG {catalog}").collect()])
wanted = policies(access, catalog, owner)
try:
    changes += apply_policies(wanted, have, catalog, run_policy)
finally:
    if changes and not dry_run:
        now = datetime.now(timezone.utc)
        rows = [
            (
                str(uuid.uuid4()), action, f"{catalog}.{name}",
                json.dumps(before) if before else None, json.dumps(after) if after else None,
                f"pr-{pr}" if pr else None, git_sha or None, actor, run_id, now,
            )
            for action, name, before, after in changes
        ]
        schema = spark.table(f"{catalog}.meta.audit_log").schema
        spark.createDataFrame(rows, schema).write.mode("append").saveAsTable(f"{catalog}.meta.audit_log")

# COMMAND ----------

summary = {"policies": len(wanted), "changes": [f"{c[0]} {c[1]}" for c in changes], "dry_run": dry_run}
print(json.dumps(summary, indent=2))
dbutils.notebook.exit(json.dumps(summary))
