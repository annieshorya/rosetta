# Databricks notebook source
# MAGIC %md
# MAGIC # Profile every bronze source column
# MAGIC
# MAGIC First task of the `rosetta-profile-and-propose` job. For each source column it records the
# MAGIC inferred type, null and distinct percentages, lengths, the five most common value **shapes**
# MAGIC and three example shapes, in `meta.column_profile`.
# MAGIC
# MAGIC A shape masks letters and digits (`Priya.Nair@Example.com` becomes `Aaaaa.Aaaa@Aaaaaaa.aaa`),
# MAGIC so the profile, and therefore the LLM prompt, never holds a raw value. The same rules are in
# MAGIC `rosetta/semantic/profile.py`, where they are unit-tested.

# COMMAND ----------

import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(".."))

from pyspark.sql import functions as F

from rosetta.semantic import load
from rosetta.semantic.profile import (
    COLLAPSE,
    MASKED_SAMPLES,
    MAX_SHAPE_LENGTH,
    SPARK_DIGIT,
    SPARK_LOWER,
    SPARK_OTHER,
    SPARK_UPPER,
    TOP_PATTERNS,
    TYPE_PATTERNS,
    infer_type,
)
from rosetta.semantic.tables import ensure_meta_tables

# COMMAND ----------

dbutils.widgets.text("catalog", "rosetta")
dbutils.widgets.text("run_id", "manual")
dbutils.widgets.text("scope", "all")  # all, or unmapped: only columns with no mapping yet (schema drift)
catalog = dbutils.widgets.get("catalog").strip()
run_id = dbutils.widgets.get("run_id").strip() or "manual"
scope = dbutils.widgets.get("scope").strip()
if scope not in ("all", "unmapped"):
    raise ValueError(f"scope must be all or unmapped, got {scope!r}")
for value in (catalog, run_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError(f"Expected letters, digits, _ or -, got {value!r}")

model = load(os.path.abspath("../../semantic"))
ensure_meta_tables(spark, catalog)
TECHNICAL = set(model.technical)
DATE, STAMP = dict(TYPE_PATTERNS)["date"], dict(TYPE_PATTERNS)["timestamp"]

# COMMAND ----------


def shape(column):
    value = F.substring(column, 1, MAX_SHAPE_LENGTH)
    for pattern, mask in ((SPARK_UPPER, "A"), (SPARK_LOWER, "a"), (SPARK_DIGIT, "9"), (SPARK_OTHER, "?")):
        value = F.regexp_replace(value, pattern, mask)
    return value


def profile_table(table, source_system):
    df = spark.table(f"{catalog}.{table}")
    columns = [c for c in df.columns if c not in TECHNICAL]
    if scope == "unmapped":
        columns = [c for c in columns if (table, c) not in model.mappings]
    if not columns:
        return []
    total = df.count()

    # One pass for the statistics of every column.
    stats = []
    for c in columns:
        value = F.col(c)
        present = value.isNotNull() & (F.trim(value) != "")
        trimmed = F.when(present, F.trim(value))
        stats += [
            F.count(trimmed).alias(f"{c}__n"),
            F.approx_count_distinct(F.when(present, value)).alias(f"{c}__distinct"),
            F.min(F.when(present, F.length(value))).alias(f"{c}__min_len"),
            F.max(F.when(present, F.length(value))).alias(f"{c}__max_len"),
            F.sum((trimmed.rlike(DATE) | trimmed.rlike(STAMP)).cast("int")).alias(f"{c}__date_or_timestamp"),
        ]
        stats += [F.sum(trimmed.rlike(p).cast("int")).alias(f"{c}__{name}") for name, p in TYPE_PATTERNS]
    s = df.agg(*stats).first().asDict()

    rows = []
    for c in columns:
        n = s[f"{c}__n"] or 0
        shares = {k: (s[f"{c}__{k}"] or 0) / n for k in [*dict(TYPE_PATTERNS), "date_or_timestamp"]} if n else {}
        shaped = df.where(F.col(c).isNotNull() & (F.trim(F.col(c)) != "")).select(shape(F.col(c)).alias("shape"))
        top = (
            shaped.groupBy(F.regexp_replace("shape", COLLAPSE, "$1").alias("pattern"))
            .count()
            .orderBy(F.desc("count"), "pattern")
            .limit(TOP_PATTERNS)
            .collect()
        )
        samples = shaped.groupBy("shape").count().orderBy(F.desc("count"), "shape").limit(MASKED_SAMPLES).collect()
        rows.append(
            (
                run_id,
                table,
                c,
                source_system,
                infer_type(shares),
                total,
                round(100 * (total - n) / total, 1) if total else 0.0,
                round(100 * min(s[f"{c}__distinct"] or 0, n) / n, 1) if n else 0.0,
                s[f"{c}__min_len"] or 0,
                s[f"{c}__max_len"] or 0,
                [(r["pattern"], round(100 * r["count"] / n, 1)) for r in top],
                [r["shape"] for r in samples],
                datetime.now(timezone.utc),
            )
        )
    return rows


# COMMAND ----------

rows = []
for table, source in model.sources.items():
    rows += profile_table(table, source.source_system)
    print(f"Profiled {table}")

schema = spark.table(f"{catalog}.meta.column_profile").schema
spark.sql(f"DELETE FROM {catalog}.meta.column_profile WHERE run_id = '{run_id}'")
spark.createDataFrame(rows, schema).write.mode("append").saveAsTable(f"{catalog}.meta.column_profile")

display(
    spark.sql(
        f"""
        SELECT table_name, column_name, inferred_type, null_pct, distinct_pct, min_len, max_len,
               transform(top_patterns, p -> concat(p.pattern, ' (', p.pct, '%)')) AS top_patterns,
               masked_samples
        FROM {catalog}.meta.column_profile WHERE run_id = '{run_id}' ORDER BY table_name, column_name
        """
    )
)
print(f"{len(rows)} columns profiled for run {run_id}")
