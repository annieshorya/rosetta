"""Read src/pipelines/*.sql, the one place the silver and gold logic is written.

The Lakeflow files are the input to the compiler, so there is no second copy of the logic that could
drift from what runs on Databricks (ADR 006).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

FILES = ("silver_conformed", "silver", "quarantine", "gold")

VIEW = re.compile(
    r"^CREATE OR REFRESH MATERIALIZED VIEW (?P<name>\w+\.\w+)(?P<head>.*?)^AS\b(?P<body>.*?);[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
RULE = re.compile(r"CONSTRAINT (\w+) EXPECT \((.*)\)(?: ON VIOLATION (DROP ROW|FAIL UPDATE))?,?\s*$", re.MULTILINE)
COMMENT = re.compile(r"^COMMENT '([^']*)'", re.MULTILINE)
ACTIONS = {"DROP ROW": "drop", "FAIL UPDATE": "fail", "": "warn"}


@dataclass(frozen=True)
class Rule:
    name: str
    expression: str  # Databricks SQL
    action: str  # drop, fail or warn


@dataclass(frozen=True)
class View:
    name: str  # schema.table
    comment: str
    rules: tuple[Rule, ...]
    body: str  # Databricks SQL


def parse(sql: str) -> list[View]:
    views = []
    for match in VIEW.finditer(sql):
        comment = COMMENT.search(match["head"])
        rules = tuple(Rule(name, expr, ACTIONS[action]) for name, expr, action in RULE.findall(match["head"]))
        if match["head"].count("CONSTRAINT ") != len(rules):
            raise ValueError(f"{match['name']}: an expectation is written in a form the compiler cannot read")
        views.append(View(match["name"], comment[1] if comment else "", rules, match["body"].strip()))
    if len(views) != len(re.findall(r"^CREATE ", sql, re.MULTILINE)):
        raise ValueError("The compiler found a CREATE statement it cannot read")
    return views


def load(root: str | Path) -> list[View]:
    """Every silver and gold view, in an order that satisfies their dependencies."""
    folder = Path(root) / "src" / "pipelines"
    return [view for name in FILES for view in parse((folder / f"{name}.sql").read_text(encoding="utf-8"))]
