"""Load and validate the semantic model (semantic/model.yaml) and the approved mappings (semantic/mappings.yaml).

Validation uses plain Python rather than pydantic: Databricks serverless ships pydantic 1.x while a
laptop or CI gets 2.x, and the same checks must run identically in all three places (ADR 004).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

PII_CATEGORIES = ("none", "name", "email", "phone", "dob", "address", "multiple")
PROPOSABLE_PII = ("none", "name", "email", "phone", "dob", "address")  # what the LLM may answer
UNMAPPED = "unmapped"
PENDING = "pending"
UNREVIEWED = "unreviewed"  # pii_category tag of a column nobody has classified yet; masked completely
NO_DESCRIPTION = "(no description proposed)"  # placeholder the exporter writes; validation refuses it

NAME = re.compile(r"^_?[a-z][a-z0-9_]*$")
TABLE = re.compile(r"^(bronze|silver|gold)\.[a-z][a-z0-9_]*$")
APPROVED_IN = re.compile(r"^pr-[0-9]+$")


class ModelError(ValueError):
    """Raised with every problem found, so one run of `validate` lists them all."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("Semantic model is invalid:\n" + "\n".join(f"  - {p}" for p in problems))


@dataclass(frozen=True)
class Attribute:
    entity: str
    name: str
    description: str
    pii: str | None  # set in model.yaml only for attributes no source column feeds

    @property
    def target(self) -> str:
        return f"{self.entity}.{self.name}"


@dataclass(frozen=True)
class Entity:
    name: str
    table: str
    description: str
    attributes: dict[str, Attribute]


@dataclass(frozen=True)
class Source:
    table: str
    source_system: str
    entity: str


@dataclass(frozen=True)
class Column:
    name: str
    description: str
    pii: str


@dataclass(frozen=True)
class Dataset:
    table: str
    entity: str | None
    columns_from: tuple[str, ...]
    columns: dict[str, Column]


@dataclass(frozen=True)
class Mapping:
    table: str
    column: str
    maps_to: str
    description: str
    pii: str
    approved_in: str | None
    proposed: dict = field(default_factory=dict)

    @property
    def entity(self) -> str | None:
        return None if self.maps_to == UNMAPPED else self.maps_to.split(".")[0]

    @property
    def changed_in_review(self) -> bool:
        """True if a reviewer changed the model's mapping or PII category."""
        if not self.proposed:
            return False
        return self.proposed.get("maps_to") != self.maps_to or self.proposed.get("pii") != self.pii


@dataclass(frozen=True)
class SemanticModel:
    entities: dict[str, Entity]
    sources: dict[str, Source]
    datasets: dict[str, Dataset]
    technical: dict[str, Column]
    mappings: dict[tuple[str, str], Mapping]

    def attribute(self, target: str) -> Attribute | None:
        entity, _, name = target.partition(".")
        found = self.entities.get(entity)
        return found.attributes.get(name) if found else None

    def attributes(self) -> list[Attribute]:
        return [a for e in self.entities.values() for a in e.attributes.values()]

    def targets(self) -> list[str]:
        return [a.target for a in self.attributes()]

    def mappings_to(self, target: str) -> list[Mapping]:
        return [m for m in self.mappings.values() if m.maps_to == target]

    def attribute_pii(self, attribute: Attribute) -> str | None:
        """The attribute's PII category: set in model.yaml, else from the approved mappings, else unknown."""
        if attribute.pii is not None:
            return attribute.pii
        categories = {m.pii for m in self.mappings_to(attribute.target)}
        return categories.pop() if len(categories) == 1 else None

    def unclassified_attributes(self) -> list[str]:
        return [a.target for a in self.attributes() if self.attribute_pii(a) is None]


# ------------------------------------------------------------------------------- parsing -------


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _unknown_keys(where: str, raw: dict, allowed: set[str], problems: list[str]) -> None:
    for key in sorted(set(raw) - allowed):
        problems.append(f"{where}: unknown key '{key}'")


def _pii(where: str, value: object, problems: list[str], allowed: tuple[str, ...] = PII_CATEGORIES) -> str:
    text = _text(value).lower()
    if text not in allowed:
        problems.append(f"{where}: pii must be one of {', '.join(allowed)}, got {value!r}")
    return text


def _described_column(where: str, name: str, raw: object, problems: list[str]) -> Column:
    if not isinstance(raw, dict):
        problems.append(f"{where}: expected description and pii")
        return Column(name, "", "none")
    _unknown_keys(where, raw, {"description", "pii"}, problems)
    if not _text(raw.get("description")):
        problems.append(f"{where}: description is missing")
    if "pii" not in raw:
        problems.append(f"{where}: pii is missing (use none if the column holds no personal data)")
    return Column(name, _text(raw.get("description")), _pii(where, raw.get("pii", "none"), problems))


def _parse_entities(raw: object, problems: list[str]) -> dict[str, Entity]:
    entities: dict[str, Entity] = {}
    if not isinstance(raw, dict) or not raw:
        problems.append("model.yaml: entities must be a non-empty mapping")
        return entities
    for name, body in raw.items():
        where = f"entities.{name}"
        if not NAME.match(str(name)):
            problems.append(f"{where}: entity names are lower snake case")
        if not isinstance(body, dict):
            problems.append(f"{where}: expected table, description and attributes")
            continue
        _unknown_keys(where, body, {"table", "description", "attributes"}, problems)
        table = _text(body.get("table"))
        if not TABLE.match(table) or not table.startswith("silver."):
            problems.append(f"{where}: table must be a silver table such as silver.{name}")
        if not _text(body.get("description")):
            problems.append(f"{where}: description is missing")
        attributes: dict[str, Attribute] = {}
        raw_attributes = body.get("attributes")
        if not isinstance(raw_attributes, dict) or not raw_attributes:
            problems.append(f"{where}: attributes must be a non-empty mapping")
            raw_attributes = {}
        for attr, value in raw_attributes.items():
            at = f"{where}.attributes.{attr}"
            if not NAME.match(str(attr)):
                problems.append(f"{at}: attribute names are lower snake case")
            if isinstance(value, str):
                description, pii = value.strip(), None
            elif isinstance(value, dict):
                _unknown_keys(at, value, {"description", "pii"}, problems)
                description = _text(value.get("description"))
                pii = _pii(at, value["pii"], problems) if "pii" in value else None
            else:
                description, pii = "", None
            if not description:
                problems.append(f"{at}: description is missing")
            attributes[str(attr)] = Attribute(str(name), str(attr), description, pii)
        entities[str(name)] = Entity(str(name), table, _text(body.get("description")), attributes)
    return entities


def _parse_sources(raw: object, entities: dict[str, Entity], problems: list[str]) -> dict[str, Source]:
    sources: dict[str, Source] = {}
    for table, body in (raw or {}).items():
        where = f"sources.{table}"
        if not TABLE.match(str(table)) or not str(table).startswith("bronze."):
            problems.append(f"{where}: sources are bronze tables such as bronze.crm_customers_raw")
        if not isinstance(body, dict):
            problems.append(f"{where}: expected source_system and entity")
            continue
        _unknown_keys(where, body, {"source_system", "entity"}, problems)
        system, entity = _text(body.get("source_system")), _text(body.get("entity"))
        if not NAME.match(system):
            problems.append(f"{where}: source_system is missing")
        if entity not in entities:
            problems.append(f"{where}: unknown entity '{entity}'")
        sources[str(table)] = Source(str(table), system, entity)
    return sources


def _parse_datasets(raw: object, entities: dict[str, Entity], problems: list[str]) -> dict[str, Dataset]:
    datasets: dict[str, Dataset] = {}
    entity_tables = {e.table for e in entities.values()}
    for table, body in (raw or {}).items():
        where = f"datasets.{table}"
        if not TABLE.match(str(table)) or str(table).startswith("bronze."):
            problems.append(f"{where}: datasets are silver or gold tables")
        if table in entity_tables:
            problems.append(f"{where}: this is an entity table; describe its columns as attributes")
        if not isinstance(body, dict):
            problems.append(f"{where}: expected entity, columns_from or columns")
            continue
        _unknown_keys(where, body, {"entity", "columns_from", "columns"}, problems)
        entity = _text(body.get("entity")) or None
        if entity is not None and entity not in entities:
            problems.append(f"{where}: unknown entity '{entity}'")
        columns_from = tuple(body.get("columns_from") or ())
        for name in columns_from:
            if name not in entities:
                problems.append(f"{where}: columns_from names unknown entity '{name}'")
        columns = {
            str(name): _described_column(f"{where}.columns.{name}", str(name), value, problems)
            for name, value in (body.get("columns") or {}).items()
        }
        if not columns_from and not columns:
            problems.append(f"{where}: needs columns_from or columns")
        datasets[str(table)] = Dataset(str(table), entity, columns_from, columns)
    return datasets


def _parse_mappings(raw: object, model_targets: set[str], sources: dict[str, Source], problems: list[str]):
    mappings: dict[tuple[str, str], Mapping] = {}
    if not isinstance(raw, dict):
        problems.append("mappings.yaml: mappings must be a mapping of source table to columns")
        return mappings
    for table, columns in raw.items():
        if table not in sources:
            problems.append(f"mappings.{table}: not a source table in model.yaml")
        for column, body in (columns or {}).items():
            where = f"mappings.{table}.{column}"
            if not isinstance(body, dict):
                problems.append(f"{where}: expected maps_to, description and pii")
                continue
            _unknown_keys(where, body, {"maps_to", "description", "pii", "approved_in", "proposed"}, problems)
            maps_to = _text(body.get("maps_to")).lower()
            if maps_to != UNMAPPED and maps_to not in model_targets:
                problems.append(f"{where}: maps_to '{maps_to}' is not an entity.attribute in model.yaml")
            if not _text(body.get("description")):
                problems.append(f"{where}: description is missing")
            elif _text(body.get("description")) == NO_DESCRIPTION:
                problems.append(f"{where}: the model gave no description; write one before merging")
            approved_in = _text(body.get("approved_in")) or None
            if approved_in not in (None, PENDING) and not APPROVED_IN.match(approved_in):
                problems.append(f"{where}: approved_in must look like pr-12, got {approved_in!r}")
            proposed = body.get("proposed") or {}
            mappings[(str(table), str(column))] = Mapping(
                table=str(table),
                column=str(column),
                maps_to=maps_to,
                description=_text(body.get("description")),
                pii=_pii(where, body.get("pii"), problems),
                approved_in=approved_in,
                proposed=proposed if isinstance(proposed, dict) else {},
            )
    return mappings


def _check_pii_consistency(model: SemanticModel, problems: list[str]) -> None:
    """A PII decision is made once: every source feeding an attribute must agree, and with model.yaml."""
    for attribute in model.attributes():
        feeding = model.mappings_to(attribute.target)
        categories = sorted({m.pii for m in feeding})
        names = ", ".join(f"{m.table}.{m.column} ({m.pii})" for m in feeding)
        if attribute.pii is not None and any(c != attribute.pii for c in categories):
            problems.append(
                f"{attribute.target} has pii {attribute.pii} in model.yaml, but these mappings disagree: {names}"
            )
        elif attribute.pii is None and len(categories) > 1:
            problems.append(f"{attribute.target} is fed by sources with different pii categories: {names}")


def parse(model_doc: dict, mappings_doc: dict | None = None) -> SemanticModel:
    """Build and validate the model from already-loaded YAML documents."""
    problems: list[str] = []
    model_doc = model_doc or {}
    mappings_doc = mappings_doc or {"version": 1, "mappings": {}}
    for name, doc in (("model.yaml", model_doc), ("mappings.yaml", mappings_doc)):
        if doc.get("version") != 1:
            problems.append(f"{name}: version must be 1")
    model_keys = {"version", "entities", "sources", "datasets", "technical_columns"}
    _unknown_keys("model.yaml", model_doc, model_keys, problems)
    _unknown_keys("mappings.yaml", mappings_doc, {"version", "mappings"}, problems)

    entities = _parse_entities(model_doc.get("entities"), problems)
    sources = _parse_sources(model_doc.get("sources"), entities, problems)
    datasets = _parse_datasets(model_doc.get("datasets"), entities, problems)
    technical = {
        str(name): _described_column(f"technical_columns.{name}", str(name), value, problems)
        for name, value in (model_doc.get("technical_columns") or {}).items()
    }
    targets = {f"{e.name}.{a}" for e in entities.values() for a in e.attributes}
    mappings = _parse_mappings(mappings_doc.get("mappings", {}), targets, sources, problems)

    model = SemanticModel(entities, sources, datasets, technical, mappings)
    _check_pii_consistency(model, problems)
    if problems:
        raise ModelError(problems)
    return model


def read_yaml(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load(semantic_dir: str | Path) -> SemanticModel:
    """Load semantic/model.yaml and semantic/mappings.yaml."""
    folder = Path(semantic_dir)
    mappings_path = folder / "mappings.yaml"
    mappings = read_yaml(mappings_path) if mappings_path.exists() else None
    return parse(read_yaml(folder / "model.yaml"), mappings)
