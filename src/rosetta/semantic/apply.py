"""Work out the comments and tags Unity Catalog should have, compare with what it has, and plan the changes.

Everything here is pure Python, so it is unit-tested without a workspace. The apply_metadata notebook
reads the current state from information_schema, calls `plan`, runs the SQL and writes the audit log.
Re-running with nothing changed plans nothing (spec FR-10).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from rosetta.semantic.model import PENDING, UNMAPPED, UNREVIEWED, Attribute, Column, SemanticModel

MANAGED_TAGS = ("pii", "pii_category", "entity", "source_system", "approved_in", "row_scope")
OBJECT_KEYWORDS = {"MATERIALIZED_VIEW": "MATERIALIZED VIEW", "STREAMING_TABLE": "STREAMING TABLE", "VIEW": "VIEW"}


@dataclass
class Desired:
    """Target comments and managed tags, keyed by 'schema.table' and ('schema.table', 'column')."""

    comments: dict[tuple[str, str], str] = field(default_factory=dict)
    column_tags: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    table_tags: dict[str, dict[str, str]] = field(default_factory=dict)
    unclassified: list[tuple[str, str]] = field(default_factory=list)  # no PII decision yet
    not_in_model: list[str] = field(default_factory=list)  # bronze/silver/gold tables the model ignores


@dataclass(frozen=True)
class Change:
    kind: str  # comment, set_tags, unset_tags, set_table_tags, unset_table_tags
    table: str  # schema.table
    column: str | None
    before: dict | str | None
    after: dict | str | None

    @property
    def object(self) -> str:
        return f"{self.table}.{self.column}" if self.column else self.table


def is_internal(table_name: str) -> bool:
    """Pipeline bookkeeping tables (materialisations, event log) are not user tables."""
    return table_name.startswith("__") or table_name.startswith("event_log_")


def pii_tags(category: str | None) -> dict[str, str]:
    if category is None:
        return {"pii_category": UNREVIEWED}  # no `pii` tag: whether it is personal data is not known
    if category == "none":
        return {"pii": "false"}
    return {"pii": "true", "pii_category": category}


def _join(values) -> str | None:
    found = sorted({v for v in values if v})
    return ",".join(found) or None


def _attribute_meta(model: SemanticModel, attribute: Attribute, with_source: bool) -> tuple[str, dict, bool]:
    feeding = model.mappings_to(attribute.target)
    category = model.attribute_pii(attribute)
    tags = {"entity": attribute.entity, **pii_tags(category)}
    if with_source:
        tags["source_system"] = _join(model.sources[m.table].source_system for m in feeding if m.table in model.sources)
    if attribute.pii is None:  # the PII decision came from approved proposals
        tags["approved_in"] = _join(m.approved_in for m in feeding if m.approved_in != PENDING)
    return attribute.description, {k: v for k, v in tags.items() if v}, category is not None


def _column_meta(column: Column, entity: str | None) -> tuple[str, dict, bool]:
    tags = {**pii_tags(column.pii), **({"entity": entity} if entity else {})}
    return column.description, tags, True


def desired_state(
    model: SemanticModel, tables: dict[str, list[str]], scopes: dict[str, str] | None = None
) -> Desired:
    """tables: the columns each existing 'schema.table' has, from information_schema.

    scopes: entity.attribute -> row_scope tag, from access.yaml. A column with no PII decision is tagged
    `unreviewed`, which hides it, so personal data in a new column is never shown while it waits for review.
    """
    desired = Desired()
    scopes = scopes or {}
    entity_tables = {e.table: e for e in model.entities.values()}

    def scoped(attribute, meta):
        if attribute.target in scopes:
            meta[1]["row_scope"] = scopes[attribute.target]
        return meta

    for table, columns in sorted(tables.items()):
        meta_for = None
        if table in model.sources:
            source = model.sources[table]
            desired.table_tags[table] = {"source_system": source.source_system, "entity": source.entity}

            def meta_for(col, source=source, table=table):
                mapping = model.mappings.get((table, col))
                if mapping is None:
                    return None
                tags = {"source_system": source.source_system, **pii_tags(mapping.pii)}
                if mapping.maps_to != UNMAPPED:
                    tags["entity"] = mapping.entity
                if mapping.approved_in and mapping.approved_in != PENDING:
                    tags["approved_in"] = mapping.approved_in
                if mapping.maps_to in scopes:
                    tags["row_scope"] = scopes[mapping.maps_to]
                return mapping.description, tags, True

        elif table in entity_tables:
            entity = entity_tables[table]
            desired.table_tags[table] = {"entity": entity.name}

            def meta_for(col, entity=entity):
                attribute = entity.attributes.get(col)
                return scoped(attribute, _attribute_meta(model, attribute, with_source=True)) if attribute else None

        elif table in model.datasets:
            dataset = model.datasets[table]
            if dataset.entity:
                desired.table_tags[table] = {"entity": dataset.entity}
            silver = table.startswith("silver.")

            def meta_for(col, dataset=dataset, silver=silver):
                if col in dataset.columns:
                    return _column_meta(dataset.columns[col], dataset.entity)
                for name in dataset.columns_from:
                    attribute = model.entities[name].attributes.get(col)
                    if attribute:
                        return scoped(attribute, _attribute_meta(model, attribute, with_source=silver))
                return None

        else:
            desired.not_in_model.append(table)
            continue

        for column in columns:
            meta = _column_meta(model.technical[column], None) if column in model.technical else meta_for(column)
            if meta is None:
                desired.unclassified.append((table, column))
                desired.column_tags[(table, column)] = pii_tags(None)
                continue
            comment, tags, classified = meta
            if comment:
                desired.comments[(table, column)] = comment
            desired.column_tags[(table, column)] = tags
            if not classified:
                desired.unclassified.append((table, column))
    return desired


def _managed(tags: dict[str, str] | None) -> dict[str, str]:
    return {k: v for k, v in (tags or {}).items() if k in MANAGED_TAGS}


def _tag_changes(table: str, column: str | None, want: dict, have: dict) -> list[Change]:
    have = _managed(have)
    to_set = {k: v for k, v in want.items() if have.get(k) != v}
    to_unset = sorted(k for k in have if k not in want)
    suffix = "" if column else "_table"
    changes = []
    if to_set:
        changes.append(Change(f"set{suffix}_tags", table, column, {k: have.get(k) for k in to_set}, to_set))
    if to_unset:
        changes.append(Change(f"unset{suffix}_tags", table, column, {k: have[k] for k in to_unset}, None))
    return changes


def plan(
    desired: Desired,
    comments: dict[tuple[str, str], str | None],
    column_tags: dict[tuple[str, str], dict[str, str]],
    table_tags: dict[str, dict[str, str]],
) -> list[Change]:
    """Only what differs. Comments are set but never cleared; managed tags are set and unset."""
    changes: list[Change] = []
    for table, want in sorted(desired.table_tags.items()):
        changes += _tag_changes(table, None, want, table_tags.get(table, {}))
    for key in sorted(desired.column_tags):
        table, column = key
        want_comment = desired.comments.get(key)
        have_comment = comments.get(key) or ""
        if want_comment and want_comment != have_comment:
            changes.append(Change("comment", table, column, have_comment or None, want_comment))
        changes += _tag_changes(table, column, desired.column_tags[key], column_tags.get(key, {}))
    return changes


# ------------------------------------------------------------------------------- SQL -----------


def quote_identifier(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def quote_string(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def full_name(catalog: str, table: str, column: str | None = None) -> str:
    parts = [catalog, *table.split("."), *([column] if column else [])]
    return ".".join(quote_identifier(p) for p in parts)


def to_sql(change: Change, catalog: str, table_types: dict[str, str]) -> str:
    keyword = OBJECT_KEYWORDS.get(table_types.get(change.table, ""), "TABLE")
    target = full_name(catalog, change.table)
    if change.kind == "comment":
        return f"COMMENT ON COLUMN {full_name(catalog, change.table, change.column)} IS {quote_string(change.after)}"
    column = f" ALTER COLUMN {quote_identifier(change.column)}" if change.column else ""
    if change.kind in ("set_tags", "set_table_tags"):
        pairs = ", ".join(f"{quote_string(k)} = {quote_string(v)}" for k, v in sorted(change.after.items()))
        return f"ALTER {keyword} {target}{column} SET TAGS ({pairs})"
    if change.kind in ("unset_tags", "unset_table_tags"):
        keys = ", ".join(quote_string(k) for k in sorted(change.before))
        return f"ALTER {keyword} {target}{column} UNSET TAGS ({keys})"
    raise ValueError(f"Unknown change kind {change.kind}")


# ------------------------------------------------------------------------------- state ---------


def state_from_rows(columns_rows, column_tag_rows, table_tag_rows, table_rows):
    """Shape information_schema rows (as dicts) into the inputs of desired_state and plan."""
    tables: dict[str, list[str]] = {}
    comments: dict[tuple[str, str], str | None] = {}
    for r in columns_rows:
        if is_internal(r["table_name"]):
            continue
        table = f"{r['table_schema']}.{r['table_name']}"
        tables.setdefault(table, []).append(r["column_name"])
        comments[(table, r["column_name"])] = r.get("comment")
    column_tags: dict[tuple[str, str], dict[str, str]] = {}
    for r in column_tag_rows:
        key = (f"{r['schema_name']}.{r['table_name']}", r["column_name"])
        column_tags.setdefault(key, {})[r["tag_name"]] = r["tag_value"]
    table_tags: dict[str, dict[str, str]] = {}
    for r in table_tag_rows:
        table_tags.setdefault(f"{r['schema_name']}.{r['table_name']}", {})[r["tag_name"]] = r["tag_value"]
    table_types = {f"{r['table_schema']}.{r['table_name']}": r["table_type"] for r in table_rows}
    return tables, comments, column_tags, table_tags, table_types
