"""The compiler: one set of Databricks SQL, the same answers from the Snowflake and BigQuery versions."""

import copy
import json

import pytest

from local_platforms import LocalBigQuery, snowflake
from local_warehouse import LocalWarehouse
from rosetta.compiler import dialects, parity, pipeline, render
from rosetta.compiler.__main__ import deploy, main
from rosetta.compiler.platforms import as_text_rows
from rosetta.generator.writer import write_dataset
from rosetta.semantic import model


@pytest.fixture(scope="module")
def views(root):
    return pipeline.load(root)


@pytest.fixture(scope="module")
def semantic(root):
    return model.load(root / "semantic")


@pytest.fixture(scope="module")
def deployed(root, small, tmp_path_factory):
    """Truth-file problems and parity metrics per platform, for the small dataset."""
    landing = tmp_path_factory.mktemp("landing")
    write_dataset(small, landing)
    bigquery = LocalBigQuery(tmp_path_factory.mktemp("bigquery"))
    found = {"bigquery": (deploy(bigquery, root, landing), parity.measure(bigquery))}
    with snowflake(tmp_path_factory.mktemp("snowflake")) as platform:
        found["snowflake"] = (deploy(platform, root, landing), parity.measure(platform))
    return found


@pytest.mark.parametrize("platform", dialects.PLATFORMS)
def test_every_table_matches_the_truth_file(deployed, platform):
    assert deployed[platform][0] == []


@pytest.mark.parametrize("platform", dialects.PLATFORMS)
def test_metrics_match_the_gold_sql_the_databricks_tests_run(deployed, small, tmp_path, platform):
    """LocalWarehouse builds silver in Python and runs gold.sql itself, so it is a separate route to the numbers."""
    local = LocalWarehouse(small.feeds, tmp_path)
    metrics = [m for m in parity.METRICS if m.name != "quarantine_by_rule"]  # LocalWarehouse has no quarantine
    for metric in metrics:
        want = parity.as_mapping(local.query(metric.sql))
        got = deployed[platform][1][metric.name]
        assert want.keys() == got.keys(), metric.name
        for key in want:
            assert parity.same(want[key], got[key], metric.exact), f"{metric.name} [{key}]"


def test_the_two_platforms_agree(deployed):
    results = {name: metrics for name, (_, metrics) in deployed.items()}
    assert parity.differences(results, reference="bigquery") == []


def test_parity_reports_a_changed_value_a_missing_key_and_a_missing_metric(deployed):
    good = deployed["bigquery"][1]
    bad = copy.deepcopy(good)
    bad["customers"]["all"] += 1
    bad["risk_band"].pop("low")
    bad.pop("billed_6m")
    found = "\n".join(parity.differences({"databricks": good, "snowflake": bad}))
    assert found.count("\n") == 2
    assert "customers [all]" in found and "risk_band [low]" in found and "billed_6m: not measured" in found


def test_tolerance_applies_only_to_floating_point_sums():
    assert parity.same(1000000.0000001, "1000000", exact=False)
    assert not parity.same(1000000.01, 1000000, exact=False)
    assert not parity.same("100.01", "100", exact=True)
    assert parity.same("100.50", 100.5, exact=True)


# ------------------------------------------------------------------------------- translation ---


def test_generated_files_are_up_to_date(root):
    assert main(["--root", str(root), "build", "--check"]) == 0


def test_no_rule_is_lost(views):
    rules = {r.name: r.action for v in views for r in v.rules}
    assert len(rules) == 12
    assert sorted(rules.values()) == ["drop"] * 8 + ["fail"] + ["warn"] * 3


@pytest.mark.parametrize("platform", dialects.PLATFORMS)
def test_an_unknown_function_stops_the_build(platform):
    with pytest.raises(dialects.TranslationError, match="SOUNDEX"):
        dialects.translate("SELECT soundex(first_name) FROM silver.customer", platform)


def test_an_unknown_date_format_stops_the_build():
    with pytest.raises(dialects.TranslationError, match="yy/M/d"):
        dialects.translate("SELECT try_to_timestamp(x, 'yy/M/d') FROM t", "snowflake")


def test_month_arithmetic_keeps_the_day():
    """Snowflake's ADD_MONTHS turns 30 November - 6 months into 31 May; Databricks gives 30 May."""
    sql = "SELECT add_months(d, -6) AS x FROM t"
    assert "DATEADD(MONTH, -6, d)" in dialects.translate(sql, "snowflake")
    assert "DATE_SUB(d, INTERVAL 6 MONTH)" in dialects.translate(sql, "bigquery")


@pytest.mark.parametrize(
    ("end", "start", "months"),
    [
        ("2026-11-30", "2026-10-31", 1),  # both month-ends
        ("2026-11-30", "2026-05-30", 6),
        ("2026-11-29", "2026-05-30", 5),
        ("2026-02-28", "2026-01-31", 1),
        ("2026-02-28", "2026-01-29", 0),
        ("2026-11-30", "2026-11-30", 0),
    ],
)
def test_whole_months_in_bigquery_follow_databricks(tmp_path, end, start, months):
    sql = f"SELECT CAST(floor(months_between(a, b)) AS INT) AS x FROM (SELECT DATE '{end}' AS a, DATE '{start}' AS b) t"
    assert LocalBigQuery(tmp_path).execute(dialects.translate(sql, "bigquery")) == [(months,)]


def test_bigquery_rows_keep_numbers_as_written(tmp_path):
    path = tmp_path / "x.json"
    path.write_text('{"a":1704758400000,"b":0.10,"c":null,"d":true,"e":"x"}\n', encoding="utf-8")
    row = json.loads(as_text_rows(path, "json", "f/x.json", "now"))
    assert row == {"a": "1704758400000", "b": "0.10", "d": "true", "e": "x", "_source_file": "f/x.json",
                   "_ingested_at": "now"}  # fmt: skip


# ------------------------------------------------------------------------------- governance ----


def test_static_columns_match_the_tables_that_were_built(views, semantic, root, small, tmp_path):
    platform = LocalBigQuery(tmp_path)
    write_dataset(small, tmp_path / "landing")
    deploy(platform, root, tmp_path / "landing")
    for table, columns in render.table_columns(views, semantic).items():
        assert [d[0] for d in platform.db.execute(f"SELECT * FROM {table} LIMIT 0").description] == columns, table


def test_every_personal_column_is_tagged_and_so_masked(views, semantic):
    protected = "\n".join(render.snowflake_protection(views, semantic))
    personal = {"first_name", "last_name", "email", "mobile", "date_of_birth", "address_line", "suburb", "postcode",
                "msisdn", "dedupe_key", "record", "dob"}  # fmt: skip
    for table, columns in render.table_columns(views, semantic).items():
        for column in personal & set(columns):
            assert f"ALTER TABLE {table} MODIFY COLUMN {column} SET TAG" in protected, f"{table}.{column}"
    assert "customer_risk MODIFY COLUMN" not in protected  # it holds no personal data


def test_tags_only_leaves_out_every_masking_policy(views, semantic):
    statements = render.snowflake_protection(views, semantic, masking=False)
    assert not any("MASKING" in s for s in statements)
    assert sum("pii_category =" in s for s in statements) > 20


def test_bigquery_descriptions_name_the_pii_category(views, semantic):
    text = "\n".join(render.descriptions("bigquery", views, semantic))
    assert "[PII: email]" in text and "[PII: none]" not in text
