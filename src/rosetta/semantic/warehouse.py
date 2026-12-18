"""Run a query on a Databricks SQL warehouse from a laptop or GitHub Actions (SQL Statement API).

The workspace cannot reach GitHub on Free Edition, so the step that opens a pull request runs
outside it and reads the proposals through this API.
"""

from __future__ import annotations

import configparser
import os
import time
from pathlib import Path


def _default_profile() -> str | None:
    """The CLI's default profile, if the environment does not already say which workspace to use."""
    if os.environ.get("DATABRICKS_HOST") or os.environ.get("DATABRICKS_CONFIG_PROFILE"):
        return None
    config = configparser.ConfigParser()
    config.read(Path.home() / ".databrickscfg")
    return config.get("__settings__", "default_profile", fallback=None)


def client(profile: str | None = None):
    from databricks.sdk import WorkspaceClient

    profile = profile or _default_profile()
    return WorkspaceClient(profile=profile) if profile else WorkspaceClient()


def pick_warehouse(workspace) -> str:
    warehouse_id = os.environ.get("DATABRICKS_WAREHOUSE_ID")
    if warehouse_id:
        return warehouse_id
    warehouses = list(workspace.warehouses.list())
    if not warehouses:
        raise RuntimeError("No SQL warehouse found. Set DATABRICKS_WAREHOUSE_ID.")
    return warehouses[0].id


def query(sql: str, profile: str | None = None, warehouse_id: str | None = None) -> list[dict]:
    from databricks.sdk.service.sql import StatementState

    workspace = client(profile)
    warehouse_id = warehouse_id or pick_warehouse(workspace)
    response = workspace.statement_execution.execute_statement(
        statement=sql, warehouse_id=warehouse_id, wait_timeout="50s"
    )
    while response.status.state in (StatementState.PENDING, StatementState.RUNNING):
        time.sleep(3)
        response = workspace.statement_execution.get_statement(response.statement_id)
    if response.status.state != StatementState.SUCCEEDED:
        message = response.status.error.message if response.status.error else response.status.state
        raise RuntimeError(f"Query failed: {message}")
    columns = [c.name for c in response.manifest.schema.columns]
    rows = list(response.result.data_array or []) if response.result else []
    for chunk in range(1, response.manifest.total_chunk_count or 1):
        part = workspace.statement_execution.get_statement_result_chunk_n(response.statement_id, chunk)
        rows += part.data_array or []
    return [dict(zip(columns, row, strict=True)) for row in rows]
