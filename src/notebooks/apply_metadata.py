# Databricks notebook source
# MAGIC %md
# MAGIC # Apply the approved semantic model to Unity Catalog
# MAGIC
# MAGIC Run by the `rosetta-apply-metadata` job after a proposal pull request is merged (the deploy
# MAGIC workflow does this on every push to main). It reads `semantic/model.yaml` and
# MAGIC `semantic/mappings.yaml` as deployed by the bundle, compares them with the comments and tags
# MAGIC in `information_schema`, and changes only what differs, so a second run changes nothing.
# MAGIC The `pii_category` and `row_scope` tags are what the policies from `protect_data` act on.
# MAGIC Every change is written to `meta.audit_log` with the pull request, Git SHA and actor.
# MAGIC
# MAGIC | Parameter | Meaning |
# MAGIC |---|---|
# MAGIC | `pr` | number of the merged pull request, recorded in the audit log |
# MAGIC | `git_sha` | commit that was deployed |
# MAGIC | `actor` | who merged it (defaults to the user running the job) |
# MAGIC | `dry_run` | `true` lists the SQL without running it |

# COMMAND ----------

import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(".."))

from rosetta.semantic import load
from rosetta.semantic.apply import desired_state, plan, state_from_rows, to_sql
from rosetta.semantic.protect import load_access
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
actor = dbutils.widgets.get("actor").strip() or spark.sql("SELECT current_user() AS u").first().u
run_id = str(uuid.uuid4())

semantic_dir = os.path.abspath("../../semantic")
model = load(semantic_dir)
access = load_access(semantic_dir, model)
ensure_meta_tables(spark, catalog)

# COMMAND ----------

SCHEMAS = "('bronze', 'silver', 'gold')"
info = f"{catalog}.information_schema"


def rows(sql):
    return [r.asDict() for r in spark.sql(sql).collect()]


tables, comments, column_tags, table_tags, table_types = state_from_rows(
    rows(f"SELECT table_schema, table_name, column_name, comment FROM {info}.columns WHERE table_schema IN {SCHEMAS}"),
    rows(
        f"SELECT schema_name, table_name, column_name, tag_name, tag_value FROM {info}.column_tags "
        f"WHERE schema_name IN {SCHEMAS}"
    ),
    rows(f"SELECT schema_name, table_name, tag_name, tag_value FROM {info}.table_tags WHERE schema_name IN {SCHEMAS}"),
    rows(f"SELECT table_schema, table_name, table_type FROM {info}.tables WHERE table_schema IN {SCHEMAS}"),
)
desired = desired_state(model, tables, access.scope_of())
changes = plan(desired, comments, column_tags, table_tags)
print(f"{len(changes)} changes planned across {len(tables)} tables")

# COMMAND ----------

now = datetime.now(timezone.utc)
audit = []
pr_tag = f"pr-{pr}" if pr else None


def record(action, obj, before, after):
    audit.append((str(uuid.uuid4()), action, obj, before, after, pr_tag, git_sha or None, actor, run_id, now))


def as_json(value):
    return None if value is None else json.dumps(value) if isinstance(value, dict) else value


applied = 0
try:
    for change in changes:
        sql = to_sql(change, catalog, table_types)
        if dry_run:
            print(sql)
            continue
        spark.sql(sql)
        applied += 1
        record(change.kind, f"{catalog}.{change.object}", as_json(change.before), as_json(change.after))
finally:
    # Written even if a statement fails, so the log always shows what was actually changed.
    if not dry_run:
        if pr_tag:
            record("approve", "semantic/mappings.yaml", None, json.dumps({"pr": pr_tag, "git_sha": git_sha}))
        record(
            "apply_run",
            catalog,
            None,
            json.dumps({"planned": len(changes), "applied": applied, "unclassified": len(desired.unclassified)}),
        )
        schema = spark.table(f"{catalog}.meta.audit_log").schema
        spark.createDataFrame(audit, schema).write.mode("append").saveAsTable(f"{catalog}.meta.audit_log")

# COMMAND ----------

if desired.unclassified:
    print(f"{len(desired.unclassified)} columns have no PII decision yet, so they are hidden:")
    for table, column in desired.unclassified:
        print(f"  {table}.{column}")
if desired.not_in_model:
    print(f"Tables not described by the semantic model: {', '.join(desired.not_in_model)}")

summary = {
    "changes": len(changes),
    "applied": applied,
    "unclassified_columns": len(desired.unclassified),
    "tables_not_in_model": desired.not_in_model,
    "pr": pr_tag,
    "dry_run": dry_run,
}
print(json.dumps(summary, indent=2))
dbutils.notebook.exit(json.dumps(summary))
