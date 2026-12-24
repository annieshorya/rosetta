# Databricks notebook source
# MAGIC %md
# MAGIC # Create the Rosetta catalog, schemas and landing volume
# MAGIC
# MAGIC Run by the `rosetta-setup` job. Safe to re-run: every statement uses `IF NOT EXISTS`.
# MAGIC
# MAGIC | Schema | Holds |
# MAGIC |---|---|
# MAGIC | `landing` | the `raw_files` volume where source files arrive |
# MAGIC | `bronze` | raw streaming tables (all strings) |
# MAGIC | `silver` | conformed, de-duplicated, quality-checked tables and the quarantine |
# MAGIC | `gold` | consumption tables |
# MAGIC | `meta` | profiles, LLM proposals, audit log, data-quality results |
# MAGIC | `ai` | Unity Catalog functions used as agent tools (Phase 3) |
# MAGIC | `governance` | functions behind the masks and row filters (Phase 5) |

# COMMAND ----------

import os
import re
import sys

dbutils.widgets.text("catalog", "rosetta")
catalog = dbutils.widgets.get("catalog").strip()
if not re.fullmatch(r"[A-Za-z0-9_]+", catalog):
    raise ValueError(f"Catalog name must be letters, digits or underscores, got {catalog!r}")

# COMMAND ----------

try:
    spark.sql(f"CREATE CATALOG IF NOT EXISTS {catalog} COMMENT 'Rosetta: governed semantic layer (synthetic data)'")
except Exception as err:
    raise RuntimeError(
        f"Could not create catalog '{catalog}'. Create it in Catalog Explorer, or set the bundle "
        "variable `catalog` to a catalog you already have (for example `workspace`) and redeploy. "
        f"Original error: {err}"
    ) from err

SCHEMAS = {
    "landing": "Raw files as delivered by the source systems",
    "bronze": "Raw streaming tables, all columns as strings",
    "silver": "Conformed, de-duplicated and quality-checked tables, plus the quarantine",
    "gold": "Consumption tables for analysts and agents",
    "meta": "Column profiles, LLM proposals, audit log and data-quality results",
    "ai": "Unity Catalog functions used as agent tools",
    "governance": "Functions behind the masks and row filters",
}
for schema, comment in SCHEMAS.items():
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS {catalog}.{schema} COMMENT '{comment}'")

spark.sql(
    f"CREATE VOLUME IF NOT EXISTS {catalog}.landing.raw_files "
    "COMMENT 'Landing zone: one folder per source feed, plus _meta with the truth file and manifest'"
)

# Phase 2 metadata tables: profiles, proposals, proposal scores and the audit log.
sys.path.insert(0, os.path.abspath(".."))
from rosetta.semantic.tables import ensure_meta_tables

ensure_meta_tables(spark, catalog)

# COMMAND ----------

display(spark.sql(f"SHOW SCHEMAS IN {catalog}"))
print(f"Landing volume: /Volumes/{catalog}/landing/raw_files")
