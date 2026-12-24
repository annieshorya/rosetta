# Databricks notebook source
# MAGIC %md
# MAGIC # Build the AI Search index over the call notes
# MAGIC
# MAGIC First task of the `rosetta-search-index` job. Safe to re-run.
# MAGIC
# MAGIC 1. Copies `note_id` and `redacted_note` from `gold.call_notes` to `ai.call_note_source`, changing only rows that
# MAGIC    differ. AI Search follows the change feed of a Delta table, so unchanged notes are not embedded again.
# MAGIC 2. Creates the endpoint and the index if they are missing. Free Edition allows one endpoint.
# MAGIC 3. Syncs the index, then checks that it holds every note.
# MAGIC
# MAGIC The index ignores masks and row filters, so it holds redacted text only and nobody is granted access to it.
# MAGIC People reach it through `ai.search_call_notes`, which applies their row filter (ADR 008).

# COMMAND ----------

import json
import os
import re
import sys
import time

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import DatabricksError, NotFound

sys.path.insert(0, os.path.abspath(".."))

from rosetta.agent.tools import SEARCH_INDEX

dbutils.widgets.text("catalog", "rosetta")
dbutils.widgets.text("embedding_endpoint", "databricks-gte-large-en")
catalog = dbutils.widgets.get("catalog").strip()
embedding_endpoint = dbutils.widgets.get("embedding_endpoint").strip()
for value in (catalog, embedding_endpoint):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError(f"Expected letters, digits, _ or -, got {value!r}")

ENDPOINT = "rosetta-search"
SOURCE = f"{catalog}.ai.call_note_source"
INDEX = f"{catalog}.ai.{SEARCH_INDEX}"
WAIT_MINUTES = 45

# COMMAND ----------

spark.sql(
    f"""
    CREATE TABLE IF NOT EXISTS {SOURCE} (note_id STRING NOT NULL, redacted_note STRING)
    COMMENT 'What the AI Search index is built from: call notes with personal details removed.'
    TBLPROPERTIES (delta.enableChangeDataFeed = true)
    """
)
spark.sql(
    f"""
    MERGE INTO {SOURCE} t
    USING (SELECT note_id, redacted_note FROM {catalog}.gold.call_notes WHERE redacted_note IS NOT NULL) s
    ON s.note_id = t.note_id
    WHEN MATCHED AND t.redacted_note IS DISTINCT FROM s.redacted_note THEN UPDATE SET redacted_note = s.redacted_note
    WHEN NOT MATCHED THEN INSERT (note_id, redacted_note) VALUES (s.note_id, s.redacted_note)
    WHEN NOT MATCHED BY SOURCE THEN DELETE
    """
)
wanted = spark.table(SOURCE).count()
print(f"{SOURCE}: {wanted} notes")
if wanted == 0:
    raise RuntimeError("gold.call_notes is empty. Run load_data first.")

# COMMAND ----------

w = WorkspaceClient()
api = "/api/2.0/vector-search"


def index_status():
    """None while the service cannot answer: it sometimes returns an error 500 during provisioning."""
    try:
        return w.api_client.do("GET", f"{api}/indexes/{INDEX}").get("status", {})
    except NotFound:
        raise
    except DatabricksError as err:
        print(f"Status not available: {err}")
        return None


endpoints = w.api_client.do("GET", f"{api}/endpoints").get("endpoints", [])
if ENDPOINT not in [e["name"] for e in endpoints]:
    if endpoints:
        print(f"Other endpoints exist ({', '.join(e['name'] for e in endpoints)}); Free Edition allows only one.")
    w.api_client.do("POST", f"{api}/endpoints", body={"name": ENDPOINT, "endpoint_type": "STANDARD"})
    print(f"Created endpoint {ENDPOINT}")

try:
    index_status()
    created = False
except NotFound:
    w.api_client.do(
        "POST",
        f"{api}/indexes",
        body={
            "name": INDEX,
            "endpoint_name": ENDPOINT,
            "primary_key": "note_id",
            "index_type": "DELTA_SYNC",
            "delta_sync_index_spec": {
                "source_table": SOURCE,
                "pipeline_type": "TRIGGERED",
                "embedding_source_columns": [
                    {"name": "redacted_note", "embedding_model_endpoint_name": embedding_endpoint}
                ],
            },
        },
    )
    created = True
    print(f"Created index {INDEX}")

# COMMAND ----------

deadline = time.monotonic() + WAIT_MINUTES * 60


def wait_until_online():
    seen = None
    while time.monotonic() < deadline:
        status = index_status()
        state = (status or {}).get("detailed_state", "")
        if state != seen:
            print(f"{time.strftime('%H:%M:%S')} {state or 'unknown'}")
            seen = state
        if "FAILED" in state:
            raise RuntimeError(f"The index failed: {json.dumps(status)}")
        if state.startswith("ONLINE") and "UPDAT" not in state and "TRIGGERED" not in state:
            return status
        # ONLINE_TRIGGERED_UPDATE is a sync in progress; ONLINE_NO_PENDING_UPDATE is a finished one.
        time.sleep(20)
    raise TimeoutError(f"The index was still {seen} after {WAIT_MINUTES} minutes. Run the job again later.")


status = wait_until_online()
if not created:
    w.api_client.do("POST", f"{api}/indexes/{INDEX}/sync")
    time.sleep(15)  # the state changes a few seconds after the request
    status = wait_until_online()

rows = int(status.get("indexed_row_count", 0))
print(f"{INDEX}: {rows} rows")
if rows != wanted:
    raise AssertionError(f"The index holds {rows} notes, expected {wanted}")
dbutils.notebook.exit(json.dumps({"notes": wanted, "indexed": rows, "created": created}))
