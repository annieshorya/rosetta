"""Compare the bronze tables with the approved mappings, and name what changed at the source (Phase 5).

Auto Loader adds a new source field to the bronze table as a new column. Silver selects its columns by name, so
nothing breaks and nothing tells anyone. This module does the telling. It compares names only, never values.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from rosetta.semantic.model import SemanticModel

NEW = "new_column"  # in bronze, not in mappings.yaml
MISSING = "missing_column"  # in mappings.yaml, no longer in bronze
RESCUED = "rescued_field"  # delivered, but Auto Loader could only keep it in _rescued_data
NONE = "none"  # recorded when a check finds nothing, so the log shows that the check ran


@dataclass(frozen=True, order=True)
class Drift:
    table: str
    column: str
    kind: str


def find_drift(
    model: SemanticModel, tables: dict[str, list[str]], rescued: dict[str, set[str]] | None = None
) -> list[Drift]:
    """tables: the columns of each bronze table. rescued: field names found in each table's _rescued_data."""
    found = []
    for table in model.sources:
        mapped = {column for t, column in model.mappings if t == table}
        present = set(tables.get(table, ())) - set(model.technical)
        found += [Drift(table, c, NEW) for c in present - mapped]
        found += [Drift(table, c, MISSING) for c in mapped - present]
        found += [Drift(table, c, RESCUED) for c in (rescued or {}).get(table, set())]
    return sorted(found)


def branch_name(columns: list[tuple[str, str]]) -> str:
    """The same new columns always give the same branch, so a daily check opens one pull request, not one a day."""
    text = "\n".join(f"{t}.{c}" for t, c in sorted(columns))
    return "drift/" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


def title(columns: list[tuple[str, str]]) -> str:
    table, column = sorted(columns)[0]
    more = f" and {len(columns) - 1} more" if len(columns) > 1 else ""
    return f"Schema drift: new column {table.split('.')[-1]}.{column}{more}"


def pr_intro(drifts: list[Drift]) -> str:
    """The top of the pull request description: what changed at the source and what merging does."""
    names = {NEW: "New", MISSING: "No longer delivered", RESCUED: "Kept in `_rescued_data` only"}
    lines = ["A source system changed. The daily drift check compared bronze with `semantic/mappings.yaml`:", ""]
    lines += ["| Change | Table | Column |", "|---|---|---|"]
    lines += [f"| {names[d.kind]} | `{d.table}` | `{d.column}` |" for d in drifts if d.kind in names]
    lines += [
        "",
        "Until this is merged, each new column is tagged `unreviewed` and hidden from everyone except the approved "
        "readers. Merging applies the PII category below, which decides how the column is masked. It does not add "
        "the column to silver: that is a change to `src/pipelines/`.",
        "",
    ]
    return "\n".join(lines) + "\n"
