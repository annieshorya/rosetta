"""Plan the Unity Catalog policies that mask personal data and filter rows (Phase 5, ADR 007).

The policies are driven by tags: `apply` tags a column with its PII category, and a policy on the catalog masks
every column that has that tag. Everything here is pure Python; the protect_data notebook runs the SQL.

A policy's comment ends with a fingerprint of its definition, for example [rosetta:1f2e3d4c]. Comparing it
with the wanted one is how a second run knows there is nothing to do.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from rosetta.semantic.apply import quote_identifier, quote_string
from rosetta.semantic.model import NAME, PII_CATEGORIES, UNREVIEWED, ModelError, SemanticModel, read_yaml

MASKED = (*(c for c in PII_CATEGORIES if c != "none"), UNREVIEWED)
EVERYONE = "account users"
FINGERPRINT = re.compile(r"\[rosetta:([0-9a-f]{8})\]$")
FUNCTION = re.compile(r"^CREATE OR REPLACE FUNCTION .*?;$", re.DOTALL | re.MULTILINE)
MISSING_PRINCIPAL = "PRINCIPAL_DOES_NOT_EXIST"


@dataclass(frozen=True)
class RowFilter:
    name: str
    group: str
    scope: str
    value: str


@dataclass(frozen=True)
class Access:
    pii_readers: str
    row_scopes: dict[str, str]  # scope name -> entity.attribute
    row_filters: tuple[RowFilter, ...]

    def scope_of(self) -> dict[str, str]:
        """entity.attribute -> the value of its row_scope tag."""
        return {target: scope for scope, target in self.row_scopes.items()}


@dataclass(frozen=True)
class Policy:
    name: str
    comment: str
    body: str  # everything after the comment
    # What to do if a group does not exist: the same policy without it, or None to leave the policy out.
    without_group: Policy | None = None

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()[:8]

    def sql(self, catalog: str) -> str:
        comment = quote_string(f"{self.comment} [rosetta:{self.fingerprint}]")
        return (
            f"CREATE OR REPLACE POLICY {quote_identifier(self.name)}\nON CATALOG {quote_identifier(catalog)}\n"
            f"COMMENT {comment}\n{self.body}"
        )


def parse_access(doc: dict, model: SemanticModel) -> Access:
    problems: list[str] = []
    if doc.get("version") != 1:
        problems.append("access.yaml: version must be 1")
    for key in sorted(set(doc) - {"version", "pii_readers", "row_scopes", "row_filters"}):
        problems.append(f"access.yaml: unknown key '{key}'")
    readers = str(doc.get("pii_readers") or "").strip()
    if not readers:
        problems.append("access.yaml: pii_readers must name a group")
    scopes = {str(k): str(v) for k, v in (doc.get("row_scopes") or {}).items()}
    for scope, target in scopes.items():
        if not NAME.match(scope):
            problems.append(f"row_scopes.{scope}: names are lower snake case")
        attribute = model.attribute(target)
        if attribute is None:
            problems.append(f"row_scopes.{scope}: '{target}' is not an entity.attribute in model.yaml")
        elif model.attribute_pii(attribute) not in (None, "none"):
            problems.append(f"row_scopes.{scope}: '{target}' is personal data; filter on a column that is not masked")
    filters = []
    for name, body in (doc.get("row_filters") or {}).items():
        body = body if isinstance(body, dict) else {}
        group, scope, value = (str(body.get(k) or "").strip() for k in ("group", "scope", "value"))
        if not NAME.match(str(name)):
            problems.append(f"row_filters.{name}: names are lower snake case")
        if not group or not value or set(body) != {"group", "scope", "value"}:
            problems.append(f"row_filters.{name}: needs exactly group, scope and value")
        if scope not in scopes:
            problems.append(f"row_filters.{name}: unknown scope '{scope}'")
        filters.append(RowFilter(str(name), group, scope, value))
    if problems:
        raise ModelError(problems)
    return Access(readers, scopes, tuple(filters))


def load_access(semantic_dir: str | Path, model: SemanticModel) -> Access:
    return parse_access(read_yaml(Path(semantic_dir) / "access.yaml"), model)


def governed_tags(access: Access) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Policies can only use governed tags: tags with a fixed list of values and control over who sets them."""
    return {
        "pii_category": ("Kind of personal data in a column. Decides how the column is masked.", MASKED),
        "row_scope": ("Column that decides which rows a team may see.", tuple(sorted(access.row_scopes))),
    }


def functions(text: str, catalog: str) -> list[str]:
    found = [m.group(0).rstrip(";") for m in FUNCTION.finditer(text)]
    if len(found) != text.count("\nCREATE "):
        raise ValueError("functions.sql has a statement that is not CREATE OR REPLACE FUNCTION ... ;")
    return [f.replace("{catalog}", catalog) for f in found]


def _except(*principals: str) -> str:
    return "EXCEPT " + ", ".join(quote_identifier(p) for p in principals)


def policies(access: Access, catalog: str, owner: str) -> list[Policy]:
    """owner: the identity that refreshes the pipeline. If a mask applied to it, the masked values would be
    written into silver and gold, so it is exempt from every policy."""
    schema = f"{quote_identifier(catalog)}.governance"
    wanted = []
    for category in MASKED:
        def mask(exempt: str, category=category) -> str:
            return (
                f"COLUMN MASK {schema}.mask_pii\nTO {quote_identifier(EVERYONE)} {exempt}\nFOR TABLES\n"
                f"MATCH COLUMNS has_tag_value('pii_category', '{category}') AS masked\n"
                f"ON COLUMN masked\nUSING COLUMNS ('{category}')"
            )

        name, comment = f"mask_{category}", f"Masks columns tagged pii_category = {category}."
        owner_only = Policy(name, comment, mask(_except(owner)))
        wanted.append(Policy(name, comment, mask(_except(owner, access.pii_readers)), owner_only))
    for f in access.row_filters:
        wanted.append(
            Policy(
                f"rows_{f.name}",
                f"{f.group} sees only rows where {access.row_scopes[f.scope]} is {f.value}.",
                f"ROW FILTER {schema}.row_matches\nTO {quote_identifier(f.group)} {_except(owner)}\nFOR TABLES\n"
                f"MATCH COLUMNS has_tag_value('row_scope', '{f.scope}') AS scope\n"
                f"USING COLUMNS (scope, {quote_string(f.value)})",
            )
        )
    return wanted


def current_fingerprints(rows: list[dict]) -> dict[str, str]:
    """Policies this project made, from SHOW POLICIES. Policies made by anyone else are left alone."""
    found = {}
    for row in rows:
        match = FINGERPRINT.search(row.get("Comment") or "")
        if match:
            found[row["Policy Name"]] = match.group(1)
    return found


def apply_policies(wanted: list[Policy], have: dict[str, str], catalog: str, run, log=print) -> list[tuple]:
    """Create or replace what differs and drop what is no longer wanted.

    run(sql) executes a statement. Returns (action, policy name, before, after) for the audit log.
    """
    changes, kept = [], set()
    for policy in wanted:
        if have.get(policy.name) == policy.fingerprint:
            kept.add(policy.name)
            continue
        candidate = policy
        try:
            run(policy.sql(catalog))
        except Exception as err:
            if MISSING_PRINCIPAL not in str(err):
                raise
            candidate = policy.without_group
            if candidate is None:
                log(f"WARNING {policy.name}: its group does not exist yet, so the policy was not created")
                # A policy that is already there stays: dropping it would show more, not less.
                kept.add(policy.name)
                continue
            log(f"WARNING {policy.name}: the reader group does not exist yet, so only the owner sees clear values")
            if have.get(policy.name) == candidate.fingerprint:
                kept.add(policy.name)
                continue
            run(candidate.sql(catalog))
        kept.add(policy.name)
        changes.append(("set_policy", policy.name, have.get(policy.name), candidate.body))
    for name in sorted(set(have) - kept):
        run(f"DROP POLICY {quote_identifier(name)} ON CATALOG {quote_identifier(catalog)}")
        changes.append(("drop_policy", name, have[name], None))
    return changes
