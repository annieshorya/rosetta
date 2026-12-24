"""Desired comments and tags, the change plan, and the SQL. No workspace needed."""

import copy

from rosetta.semantic import parse
from rosetta.semantic.apply import Change, desired_state, plan, state_from_rows, to_sql
from semantic_fixtures import COLUMNS, model_doc, perfect_mappings

TYPES = {t: ("STREAMING_TABLE" if t.startswith("bronze.") else "MATERIALIZED_VIEW") for t in COLUMNS}


def approved_model():
    return parse(model_doc(), perfect_mappings("pr-7"))


def simulate(changes, comments, column_tags, table_tags):
    """What Unity Catalog looks like after running the changes."""
    comments, column_tags, table_tags = copy.deepcopy((comments, column_tags, table_tags))
    for c in changes:
        key = (c.table, c.column)
        if c.kind == "comment":
            comments[key] = c.after
        elif c.kind == "set_tags":
            column_tags.setdefault(key, {}).update(c.after)
        elif c.kind == "unset_tags":
            for k in c.before:
                column_tags[key].pop(k)
        elif c.kind == "set_table_tags":
            table_tags.setdefault(c.table, {}).update(c.after)
        elif c.kind == "unset_table_tags":
            for k in c.before:
                table_tags[c.table].pop(k)
    return comments, column_tags, table_tags


def test_pii_decided_at_the_source_flows_to_silver_and_gold():
    d = desired_state(approved_model(), COLUMNS)
    tags = d.column_tags
    assert tags[("bronze.crm_customers_raw", "email")] == {
        "pii": "true", "pii_category": "email", "entity": "customer", "source_system": "crm", "approved_in": "pr-7"}
    assert tags[("silver.customer", "email")] == {
        "pii": "true", "pii_category": "email", "entity": "customer", "source_system": "crm", "approved_in": "pr-7"}
    assert tags[("gold.customer_360", "email")] == {
        "pii": "true", "pii_category": "email", "entity": "customer", "approved_in": "pr-7"}
    assert tags[("gold.customer_360", "billed_6m_aud")] == {"pii": "false", "entity": "customer"}
    assert tags[("silver.quarantine", "record")] == {"pii": "true", "pii_category": "multiple"}
    assert tags[("silver.service", "service_type")] == {"pii": "false", "entity": "service"}
    assert d.table_tags["bronze.usage_events_raw"] == {"source_system": "usage", "entity": "usage_event"}


def test_comments_come_from_the_model():
    d = desired_state(approved_model(), COLUMNS)
    assert d.comments[("silver.customer", "email")] == "Customer's contact email address, trimmed and lower-cased."
    assert d.comments[("gold.customer_360", "email")] == d.comments[("silver.customer", "email")]
    assert d.comments[("bronze.crm_customers_raw", "email")] == "Source column email."
    assert d.comments[("gold.usage_daily", "voice_minutes")] == "Voice call time that day, in minutes."


def test_every_column_is_classified_once_every_source_column_is_approved():
    d = desired_state(approved_model(), COLUMNS)
    assert d.unclassified == []
    assert d.not_in_model == []
    gold = [k for k in d.column_tags if k[0].startswith("gold.")]
    assert all(k in d.comments for k in gold), "every gold column needs a description"


def test_before_any_approval_nothing_is_guessed_and_everything_is_hidden():
    d = desired_state(parse(model_doc(), None), COLUMNS)
    assert d.column_tags[("bronze.crm_customers_raw", "email")] == {"pii_category": "unreviewed"}
    assert d.column_tags[("silver.customer", "email")]["pii_category"] == "unreviewed"
    assert "pii" not in d.column_tags[("silver.customer", "email")]
    assert ("silver.customer", "email") in d.unclassified
    assert d.column_tags[("silver.customer", "customer_key")]["pii"] == "false"  # set in model.yaml


def test_second_apply_changes_nothing():
    d = desired_state(approved_model(), COLUMNS)
    first = plan(d, {}, {}, {})
    assert len(first) > 100
    after = simulate(first, {}, {}, {})
    assert plan(d, *after) == []


def test_stale_managed_tags_are_removed_and_other_tags_are_left_alone():
    d = desired_state(approved_model(), COLUMNS)
    comments, column_tags, table_tags = simulate(plan(d, {}, {}, {}), {}, {}, {})
    column_tags[("silver.customer", "email")]["pii_category"] = "phone"
    # customer_key's PII is set in model.yaml, not by an approved proposal, so it has no approved_in.
    column_tags[("silver.customer", "customer_key")]["approved_in"] = "pr-1"
    column_tags[("silver.customer", "customer_key")]["owner"] = "finance"  # not ours
    changes = plan(d, comments, column_tags, table_tags)
    fix = Change("set_tags", "silver.customer", "email", {"pii_category": "phone"}, {"pii_category": "email"})
    assert fix in changes
    unset = [c for c in changes if c.kind == "unset_tags"]
    assert len(unset) == 1 and unset[0].before == {"approved_in": "pr-1"}
    assert all("owner" not in (c.before or {}) for c in changes)


def test_sql_is_quoted_and_uses_the_right_object_type():
    comment = Change("comment", "silver.customer", "email", None, "Customer's email, as \\ typed")
    assert to_sql(comment, "rosetta", TYPES) == (
        "COMMENT ON COLUMN `rosetta`.`silver`.`customer`.`email` IS 'Customer\\'s email, as \\\\ typed'"
    )
    tags = Change("set_tags", "bronze.crm_customers_raw", "email", {}, {"pii": "true", "pii_category": "email"})
    assert to_sql(tags, "rosetta", TYPES) == (
        "ALTER STREAMING TABLE `rosetta`.`bronze`.`crm_customers_raw` ALTER COLUMN `email` "
        "SET TAGS ('pii' = 'true', 'pii_category' = 'email')"
    )
    unset = Change("unset_table_tags", "gold.customer_360", None, {"entity": "x"}, None)
    assert to_sql(unset, "rosetta", TYPES) == (
        "ALTER MATERIALIZED VIEW `rosetta`.`gold`.`customer_360` UNSET TAGS ('entity')"
    )


def test_pipeline_internal_tables_are_ignored():
    columns = [
        {"table_schema": "silver", "table_name": "customer", "column_name": "email", "comment": None},
        {"table_schema": "silver", "table_name": "__materialization_mat_1_customer_1", "column_name": "email",
         "comment": None},
        {"table_schema": "silver", "table_name": "event_log_abc", "column_name": "level", "comment": None},
    ]
    tables, *_ = state_from_rows(columns, [], [], [])
    assert tables == {"silver.customer": ["email"]}


def test_unknown_tables_are_reported():
    d = desired_state(approved_model(), {**COLUMNS, "gold.new_table": ["x"]})
    assert d.not_in_model == ["gold.new_table"]
