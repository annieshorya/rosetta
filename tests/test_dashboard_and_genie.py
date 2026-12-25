"""The dashboard and Genie space files: they fit the columns that exist and never show personal data.

Whether the SQL runs is only known on Databricks. These tests catch the mistakes that break a widget silently.
"""

import json
import re

import pytest

from semantic_fixtures import COLUMNS, ROOT

PERSONAL = {"first_name", "last_name", "email", "mobile", "date_of_birth"}
DASHBOARD = json.loads((ROOT / "src" / "dashboards" / "governance.lvdash.json").read_text(encoding="utf-8"))
GENIE = json.loads((ROOT / "src" / "genie" / "churn.geniespace.json").read_text(encoding="utf-8"))
QUERIES = {d["name"]: "".join(d["queryLines"]) for d in DASHBOARD["datasets"]}
WIDGETS = [(p["name"], i["widget"], i["position"]) for p in DASHBOARD["pages"] for i in p["layout"]]


def field_names(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "fieldName":
                yield value
            else:
                yield from field_names(value)
    elif isinstance(node, list):
        for value in node:
            yield from field_names(value)


@pytest.mark.parametrize("widget", [w for _, w, _ in WIDGETS if "spec" in w], ids=lambda w: w["name"])
def test_widgets_show_fields_their_query_returns(widget):
    query = widget["queries"][0]["query"]
    assert query["datasetName"] in QUERIES
    assert set(field_names(widget["spec"]["encodings"])) == {f["name"] for f in query["fields"]}
    for field in query["fields"]:
        for column in re.findall(r"`(\w+)`", field["expression"]):
            assert re.search(rf"\b{column}\b", QUERIES[query["datasetName"]]), column


def test_widgets_fill_the_page_without_overlapping():
    for page in DASHBOARD["pages"]:
        cells = [
            (x, y)
            for p in (i["position"] for i in page["layout"])
            for x in range(p["x"], p["x"] + p["width"])
            for y in range(p["y"], p["y"] + p["height"])
        ]
        assert len(cells) == len(set(cells)) == 12 * (max(y for _, y in cells) + 1), page["name"]


def test_the_dashboard_never_reads_rejected_rows_or_customer_tables():
    for name, sql in QUERIES.items():
        assert not re.search(r"\.record\b|\bgold\.\w|\bbronze\.\w", sql), name
        assert not PERSONAL & set(re.findall(r"\w+", sql)), name
    assert {t for q in QUERIES.values() for t in re.findall(r"\bsilver\.(\w+)", q)} == {"quarantine"}


def test_viewers_use_their_own_access():
    assert "embed_credentials: false" in (ROOT / "resources" / "governance.dashboard.yml").read_text(encoding="utf-8")


def test_genie_describes_real_columns_and_hides_every_personal_one():
    tables = {t["identifier"].removeprefix("rosetta."): t["column_configs"] for t in GENIE["data_sources"]["tables"]}
    for table, configs in tables.items():
        real = set(COLUMNS[table])
        assert {c["column_name"] for c in configs} <= real, table
        assert {c["column_name"] for c in configs if c.get("exclude")} == PERSONAL & real, table


def test_genie_lists_are_in_the_order_the_api_accepts():
    tables = GENIE["data_sources"]["tables"]
    assert [t["identifier"] for t in tables] == sorted(t["identifier"] for t in tables)
    for t in tables:
        names = [c["column_name"] for c in t["column_configs"]]
        assert names == sorted(names), t["identifier"]
    lists = [GENIE["config"]["sample_questions"], *GENIE["instructions"].values()]
    ids = [[item["id"] for item in items] for items in lists]
    assert all(group == sorted(group) for group in ids)
    every = [i for group in ids for i in group]
    assert len(every) == len(set(every)) and all(re.fullmatch(r"[0-9a-f]{32}", i) for i in every)


def test_genie_examples_use_listed_tables_and_no_personal_data():
    listed = {t["identifier"] for t in GENIE["data_sources"]["tables"]}
    for example in GENIE["instructions"]["example_question_sqls"]:
        sql = "".join(example["sql"])
        assert set(re.findall(r"rosetta\.\w+\.\w+", sql)) <= listed
        assert not PERSONAL & set(re.findall(r"\w+", sql))
        assert "current_date" not in sql
