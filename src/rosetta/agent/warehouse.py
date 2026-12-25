"""The same governed functions as LangChain tools, run on a SQL warehouse as one particular person (Phase 6).

The evaluation job uses Databricks' UCFunctionToolkit, which runs as the job's identity. The app needs each
question to run as the person asking, so that their masks and row filters apply. These tools take a `run`
callable that is bound to that person's token.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Sequence

from langchain_core.tools import StructuredTool
from pydantic import Field, create_model

from rosetta.agent.tools import TOOL_NAMES, Function

PYTHON_TYPES = {"BIGINT": int, "INT": int, "STRING": str}
NO_ROWS = "No rows."
# run(sql, [(name, value, type)]) returns (column names, rows)
Run = Callable[[str, list[tuple[str, object, str]]], tuple[list[str], list[Sequence]]]


class LookupFailed(RuntimeError):
    """A governed function could not be run. `function` is its name."""

    def __init__(self, function: str, reason: str) -> None:
        super().__init__(f"{function}: {reason}")
        self.function = function


def _tool(function: Function, catalog: str, run: Run) -> StructuredTool:
    types = {p.name: p.type for p in function.params}
    fields = {
        p.name: (
            (PYTHON_TYPES[p.type], Field(description=p.comment))
            if p.default is None
            else (PYTHON_TYPES[p.type] | None, Field(default=None, description=p.comment))
        )
        for p in function.params
    }

    def call(**arguments) -> str:
        # Left out, not sent as NULL, so the function's own default applies.
        given = [(name, value, types[name]) for name, value in arguments.items() if value is not None]
        named = ", ".join(f"{name} => :{name}" for name, _, _ in given)
        try:
            columns, rows = run(f"SELECT * FROM {catalog}.ai.{function.name}({named})", given)
        except Exception as err:
            raise LookupFailed(function.name, str(err)) from err
        if not rows:
            return NO_ROWS
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)
        return out.getvalue()

    return StructuredTool.from_function(
        func=call,
        name=function.name,
        description=function.comment,
        args_schema=create_model(f"{function.name}_arguments", **fields),
    )


def build_tools(functions: Sequence[Function], catalog: str, run: Run) -> list[StructuredTool]:
    by_name = {f.name: f for f in functions}
    return [_tool(by_name[name], catalog, run) for name in TOOL_NAMES]


def warehouse_runner(client, warehouse_id: str) -> Run:
    """Run statements through the SQL Statement API with the client's own identity."""
    from databricks.sdk.service.sql import (
        ExecuteStatementRequestOnWaitTimeout,
        StatementParameterListItem,
        StatementState,
    )

    def run(sql, parameters):
        response = client.statement_execution.execute_statement(
            statement=sql,
            warehouse_id=warehouse_id,
            parameters=[StatementParameterListItem(name=n, value=str(v), type=t) for n, v, t in parameters],
            wait_timeout="50s",
            on_wait_timeout=ExecuteStatementRequestOnWaitTimeout.CANCEL,
        )
        if response.status.state != StatementState.SUCCEEDED:
            error = response.status.error
            raise RuntimeError(error.message if error else f"The query ended as {response.status.state}")
        columns = [c.name for c in response.manifest.schema.columns]
        return columns, (response.result.data_array if response.result else None) or []

    return run
