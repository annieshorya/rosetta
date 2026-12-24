"""Read src/agent/tools.sql, the Unity Catalog functions the agent may call.

The allow-list lives here: the agent is built from these names, not from whatever is in the
`ai` schema, so a function added there later does not become a tool by accident.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TOOL_NAMES = (
    "get_customer_summary", "get_billing_history", "get_usage_trend", "list_at_risk_customers",
    "get_call_notes", "search_call_notes",
)  # fmt: skip
SEARCH_INDEX = "call_note_index"  # schema ai; built by src/notebooks/build_search_index.py

FUNCTION = re.compile(
    r"CREATE OR REPLACE FUNCTION \{catalog\}\.ai\.(?P<name>\w+)\(\n(?P<params>.*?)\n\)\n"
    r"RETURNS TABLE \(\n(?P<returns>.*?)\n\)\n"
    r"COMMENT '(?P<comment>[^']*)'\nRETURN\n(?P<body>.*?);\s*(?=\n--|\nCREATE|\Z)",
    re.DOTALL,
)
PARAM = re.compile(r"^\s*(\w+) (\w+)(?: DEFAULT (\S+))? COMMENT '([^']*)',?$", re.MULTILINE)
RETURN_COLUMN = re.compile(r"(\w+) ([A-Z]+(?:\(\d+, \d+\))?)")


@dataclass(frozen=True)
class Param:
    name: str
    type: str
    default: str | None
    comment: str


@dataclass(frozen=True)
class Function:
    name: str
    params: tuple[Param, ...]
    columns: tuple[str, ...]
    comment: str
    body: str
    sql: str


def parse_functions(text: str) -> list[Function]:
    """Every function in tools.sql, still with the {catalog} placeholder."""
    found = [
        Function(
            name=m["name"],
            params=tuple(Param(n, t, d or None, c) for n, t, d, c in PARAM.findall(m["params"])),
            columns=tuple(name for name, _ in RETURN_COLUMN.findall(m["returns"])),
            comment=m["comment"],
            body=m["body"],
            sql=m.group(0).rstrip().rstrip(";"),
        )
        for m in FUNCTION.finditer(text)
    ]
    if len(found) != text.count("\nCREATE "):
        raise ValueError("tools.sql has a function that does not follow the file's layout")
    return found


def _check_catalog(catalog: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_]+", catalog):
        raise ValueError(f"Catalog name must be letters, digits or underscores, got {catalog!r}")


def render_functions(text: str, catalog: str) -> dict[str, str]:
    """CREATE FUNCTION statements ready to run, by function name."""
    _check_catalog(catalog)
    return {f.name: f.sql.replace("{catalog}", catalog) for f in parse_functions(text)}


def function_names(catalog: str) -> list[str]:
    _check_catalog(catalog)
    return [f"{catalog}.ai.{name}" for name in TOOL_NAMES]
