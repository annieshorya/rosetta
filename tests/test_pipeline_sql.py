"""Static checks on the pipeline SQL and bundle files. They need no Databricks workspace."""

import re

import pytest

EXPECTATION = re.compile(
    r"CONSTRAINT (\w+) EXPECT \((.*)\)(?: ON VIOLATION (DROP ROW|FAIL UPDATE))?,?\s*$", re.MULTILINE
)

THE_12_EXPECTATIONS = {
    "customer_key_not_null": "DROP ROW",
    "customer_key_unique": "FAIL UPDATE",
    "valid_email": None,
    "signup_not_in_future": "DROP ROW",
    "invoice_id_not_null": "DROP ROW",
    "amount_non_negative": "DROP ROW",
    "currency_accepted": None,
    "invoice_has_known_customer": "DROP ROW",
    "event_ts_not_null": "DROP ROW",
    "event_ts_not_in_future": "DROP ROW",
    "quantity_non_negative": "DROP ROW",
    "event_type_accepted": None,
}


@pytest.fixture(scope="module")
def sql(root):
    return {path.stem: path.read_text(encoding="utf-8") for path in (root / "src" / "pipelines").glob("*.sql")}


@pytest.fixture(scope="module")
def expectations(sql):
    return [(name, expr, action) for name, expr, action in EXPECTATION.findall(sql["silver"])]


def test_there_are_exactly_the_12_planned_expectations(expectations):
    assert {name: (action or None) for name, _, action in expectations} == THE_12_EXPECTATIONS


def test_quarantine_uses_the_same_conditions_as_every_drop_rule(sql, expectations):
    for name, expression, action in expectations:
        if action == "DROP ROW":
            assert f"NOT ({expression})" in sql["quarantine"], f"{name}: condition differs in quarantine.sql"
            assert f"'{name}'" in sql["quarantine"], f"{name}: rule name missing from quarantine.sql"


def test_truth_file_rule_names_match_the_sql(small, expectations):
    drop_rules = {name for name, _, action in expectations if action == "DROP ROW"}
    truth_rules = {key.split(":")[1] for key in small.truth["expected"]["quarantine_rows_by_rule"]}
    assert truth_rules == drop_rules | {"duplicate"}
    warn_rules = {name for name, _, action in expectations if not action}
    assert set(small.truth["expected"]["warning_failures"]) == warn_rules


def test_every_table_the_verify_job_checks_is_defined(sql, small):
    created = r"CREATE OR REFRESH (?:STREAMING TABLE|MATERIALIZED VIEW) (\w+\.\w+)"
    defined = set(re.findall(created, "".join(sql.values())))
    expected = small.truth["expected"]
    wanted = {f"bronze.{t}" for t in expected["bronze_rows"]}
    wanted |= {f"silver.{t}" for t in expected["silver_rows"]}
    wanted |= {f"gold.{t}" for t in expected["gold_rows"]}
    assert wanted <= defined, wanted - defined


def test_bundle_file_references_exist(root):
    for yml in (root / "resources").glob("*.yml"):
        text = yml.read_text(encoding="utf-8")
        for ref in re.findall(r"(?:path|notebook_path): (\.\./\S+)", text):
            assert (yml.parent / ref).resolve().exists(), f"{yml.name} points to a missing file: {ref}"
