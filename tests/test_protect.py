"""Masks, row filters and their policies. The functions run in DuckDB; no workspace needed."""

import re

import duckdb
import pytest
import sqlglot

from rosetta.semantic import ModelError, parse
from rosetta.semantic.apply import desired_state
from rosetta.semantic.model import read_yaml
from rosetta.semantic.protect import (
    MASKED,
    apply_policies,
    current_fingerprints,
    functions,
    governed_tags,
    parse_access,
    policies,
)
from semantic_fixtures import COLUMNS, ROOT, model_doc, perfect_mappings

MODEL = parse(model_doc(), perfect_mappings())
DOC = read_yaml(ROOT / "semantic" / "access.yaml")
ACCESS = parse_access(DOC, MODEL)
SQL = (ROOT / "src" / "governance" / "functions.sql").read_text(encoding="utf-8")
OWNER = "owner@example.com"


@pytest.fixture(scope="module")
def db():
    """Both functions as DuckDB macros, translated from the SQL that ships."""
    con = duckdb.connect()
    for sql in functions(SQL, "rosetta"):
        name = re.search(r"governance\.(\w+)\(([^)]*)\)", sql)
        params = ", ".join(p.split()[0] for p in name[2].split(","))
        body = sqlglot.transpile(sql.split("\nRETURN\n")[1], read="databricks", write="duckdb")[0]
        con.execute(f"CREATE MACRO {name[1]}({params}) AS {body}")
    return con


@pytest.mark.parametrize(
    "category, value, shown",
    [
        ("name", "Priya", "***"),
        ("address", "2000", "***"),
        ("email", "Priya.Nair@Example.com ", "***@example.com"),
        ("email", "priya.nairexample.com", "***"),  # broken addresses still hold the name
        ("email", "priya@nair@example.com", "***"),
        ("phone", "+61412345678", "*** *** 678"),
        ("phone", "0412 345 678", "*** *** 678"),
        ("phone", "678", "***"),
        ("dob", "1987-02-05", "1987-01-01"),
        ("dob", "05/02/1987", "1987-01-01"),
        ("dob", "unknown", None),
        ("multiple", '{"email":"a@b.c"}', None),
        ("unreviewed", "anything", None),
        ("a category added later", "anything", None),
        ("name", None, None),
    ],
)
def test_masked_values(db, category, value, shown):
    assert db.execute("SELECT mask_pii(?::VARCHAR, ?)", [value, category]).fetchone()[0] == shown


def test_no_generated_personal_value_survives_its_mask(db, small):
    kinds = {"first_name": "name", "last_name": "name", "email": "email", "mobile": "phone", "dob": "dob",
             "address_line": "address", "suburb": "address", "postcode": "address"}
    for column, category in kinds.items():
        values = {r[column] for r in small.feeds["crm_customers"] if r[column]}
        for value in values:
            shown = db.execute("SELECT mask_pii(?::VARCHAR, ?)", [value, category]).fetchone()[0]
            assert shown != value
            if category == "email":
                assert value.strip().split("@")[0].lower() not in shown


def test_a_missing_scope_value_is_never_shown_to_a_filtered_team(db):
    for value, allowed in (("NSW", True), (" nsw", True), ("VIC", False), (None, False)):
        assert db.execute("SELECT row_matches(?::VARCHAR, 'NSW')", [value]).fetchone()[0] is allowed


def test_every_tag_value_a_column_can_get_has_a_policy():
    tables = {**COLUMNS, "bronze.billing_accounts_raw": [*COLUMNS["bronze.billing_accounts_raw"], "billing_email"]}
    tags = desired_state(MODEL, tables, ACCESS.scope_of()).column_tags
    used = {t["pii_category"] for t in tags.values() if "pii_category" in t}
    assert used == set(MASKED) == set(governed_tags(ACCESS)["pii_category"][1])
    text = "\n".join(p.body for p in policies(ACCESS, "rosetta", OWNER))
    assert all(f"has_tag_value('pii_category', '{c}')" in text for c in used)


def test_a_new_source_column_is_hidden_until_it_is_reviewed():
    tables = {"bronze.billing_accounts_raw": [*COLUMNS["bronze.billing_accounts_raw"], "billing_email"]}
    desired = desired_state(MODEL, tables)
    assert desired.column_tags[("bronze.billing_accounts_raw", "billing_email")] == {"pii_category": "unreviewed"}
    assert desired.unclassified == [("bronze.billing_accounts_raw", "billing_email")]


def test_the_state_column_is_tagged_wherever_customers_are_listed():
    tags = desired_state(MODEL, COLUMNS, ACCESS.scope_of()).column_tags
    scoped = {table for (table, _), t in tags.items() if t.get("row_scope") == "state"}
    assert {"bronze.crm_customers_raw", "silver.customer_conformed", "silver.customer"} <= scoped
    # Every gold table about single customers, or the row filter would not apply to it.
    per_customer = {t for t, columns in COLUMNS.items() if t.startswith("gold.") and "customer_key" in columns}
    assert {t for t in scoped if t.startswith("gold.")} == per_customer


def test_the_pipeline_owner_is_exempt_from_every_policy():
    for policy in policies(ACCESS, "rosetta", OWNER):
        assert f"`{OWNER}`" in policy.body.split("EXCEPT ")[1].split("\n")[0], policy.name


class FakeCatalog:
    def __init__(self, groups=()):
        self.groups, self.policies = set(groups), {}

    def run(self, sql):
        name = re.search(r"POLICY `(\w+)`", sql)[1]
        if sql.startswith("DROP"):
            del self.policies[name]
            return
        for group in re.findall(r"`(\w+)`", " ".join(re.findall(r"^TO .*$", sql, re.MULTILINE))):
            if group not in self.groups:
                raise RuntimeError(f"[PRINCIPAL_DOES_NOT_EXIST.POLICY_PRINCIPAL_DOES_NOT_EXIST] {group}")
        self.policies[name] = {"Policy Name": name, "Comment": re.search(r"COMMENT '(.*)'", sql)[1]}

    def apply(self, access=ACCESS):
        have = current_fingerprints(list(self.policies.values()))
        return apply_policies(policies(access, "rosetta", OWNER), have, "rosetta", self.run, log=lambda _: None)


def test_policies_are_created_once_and_upgraded_when_the_groups_appear():
    catalog = FakeCatalog()
    assert {name for _, name, *_ in catalog.apply()} == {f"mask_{c}" for c in MASKED}  # no group to filter yet
    assert catalog.apply() == []
    catalog.groups |= {"pii_readers", "rosetta_nsw_team"}
    assert len(catalog.apply()) == len(MASKED) + 1
    assert catalog.apply() == []


def test_a_removed_filter_is_dropped_and_other_policies_are_left_alone():
    catalog = FakeCatalog({"pii_readers", "rosetta_nsw_team"})
    catalog.apply()
    catalog.policies["someone_elses"] = {"Policy Name": "someone_elses", "Comment": "by hand"}
    changes = catalog.apply(parse_access({**DOC, "row_filters": {}}, MODEL))
    assert [(c[0], c[1]) for c in changes] == [("drop_policy", "rows_nsw_team_sees_nsw")]
    assert "someone_elses" in catalog.policies


def test_other_errors_are_not_swallowed():
    def broken(sql):
        raise RuntimeError("PERMISSION_DENIED")

    with pytest.raises(RuntimeError, match="PERMISSION_DENIED"):
        apply_policies(policies(ACCESS, "rosetta", OWNER), {}, "rosetta", broken)


def test_access_problems_are_listed_together():
    doc = {"version": 1, "row_scopes": {"state": "customer.region", "contact": "customer.email"},
           "row_filters": {"x": {"group": "g", "scope": "country"}}, "colour": 1}
    with pytest.raises(ModelError) as err:
        parse_access(doc, MODEL)
    text = str(err.value)
    for expected in ("unknown key 'colour'", "pii_readers must name", "'customer.region' is not", "is personal data",
                     "needs exactly group", "unknown scope 'country'"):
        assert expected in text
