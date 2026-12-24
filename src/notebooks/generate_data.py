# Databricks notebook source
# MAGIC %md
# MAGIC # Generate the synthetic sources into the landing volume
# MAGIC
# MAGIC Writes the seeded AcmeTel files (CRM, billing accounts, invoices, usage events) to
# MAGIC `/Volumes/<catalog>/landing/raw_files/`, plus `_meta/truth.json` (what was injected) and
# MAGIC `_meta/manifest.json` (rows and checksums per file). Run by the `rosetta-load-data` job.
# MAGIC
# MAGIC | Parameter | Meaning |
# MAGIC |---|---|
# MAGIC | `seed` | same seed, same files, on any machine |
# MAGIC | `batch` | `all`, or one batch number to load incrementally (1, then 2, then 3) |
# MAGIC | `size` | `full` (about 5,000 customers) or `small` (200, for quick tests) |
# MAGIC | `schema_drift` | `true` makes billing send a new field, `billing_email`, from the last batch on |
# MAGIC | `reset` | `true` deletes the landed files first. Then run a **full refresh** of the pipeline. |

# COMMAND ----------

import os
import sys
from dataclasses import replace

# This notebook's folder is the working directory; the rosetta package is one level up, in src/.
sys.path.insert(0, os.path.abspath(".."))

from rosetta.generator import FEEDS, GeneratorConfig, generate, parse_batches, write_dataset

# COMMAND ----------

dbutils.widgets.text("catalog", "rosetta")
dbutils.widgets.text("seed", "42")
dbutils.widgets.text("batch", "all")
dbutils.widgets.text("size", "full")
dbutils.widgets.text("reset", "false")
dbutils.widgets.text("schema_drift", "false")

catalog = dbutils.widgets.get("catalog").strip()
seed = int(dbutils.widgets.get("seed"))
size = dbutils.widgets.get("size").strip().lower()
reset = dbutils.widgets.get("reset").strip().lower() == "true"
landing = f"/Volumes/{catalog}/landing/raw_files"

config = GeneratorConfig.small(seed=seed) if size == "small" else GeneratorConfig(seed=seed)
config = replace(config, schema_drift=dbutils.widgets.get("schema_drift").strip().lower() == "true")
batches = parse_batches(dbutils.widgets.get("batch"), config.n_batches)

# COMMAND ----------

if reset:
    for folder in [feed.folder for feed in FEEDS] + ["_meta"]:
        dbutils.fs.rm(f"{landing}/{folder}", True)
    print("Landed files deleted. Run a FULL REFRESH of the rosetta-medallion pipeline after this load.")

dataset = generate(config)
result = write_dataset(dataset, landing, batches=batches)

for item in result["files"]:
    print(f"{item['status']:>9}  {item['rows']:>8,} rows  {item['path']}")
print(f"\nSeed {seed}, size {size}, batches {batches or 'all'} -> {landing}")
