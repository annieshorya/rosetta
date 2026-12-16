"""The profiler describes values by shape only, and nothing else can reach the prompt."""

import pytest

from rosetta.semantic import load
from rosetta.semantic.profile import collapse, only_shapes, profile_values, shape
from rosetta.semantic.prompt import build_prompt, read_template
from semantic_fixtures import ROOT

FEEDS = {
    "bronze.crm_customers_raw": "crm_customers",
    "bronze.billing_accounts_raw": "billing_accounts",
    "bronze.billing_invoices_raw": "billing_invoices",
    "bronze.usage_events_raw": "usage_events",
}
PERSONAL = {
    "bronze.crm_customers_raw": ("first_name", "last_name", "email", "mobile", "dob", "address_line", "suburb"),
    "bronze.billing_accounts_raw": ("msisdn",),
    "bronze.usage_events_raw": ("msisdn",),
}


def as_text(value):
    """How a value looks in bronze, where every column is a string."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def profiles(dataset):
    for table, feed in FEEDS.items():
        rows = dataset.feeds[feed]
        for column in rows[0]:
            yield table, column, [as_text(r[column]) for r in rows], profile_values(as_text(r[column]) for r in rows)


def test_shapes():
    assert shape("Priya.Nair@Example.com") == "Aaaaa.Aaaa@Aaaaaaa.aaa"
    assert collapse(shape("Priya.Nair@Example.com")) == "Aa.Aa@Aa.a"
    assert shape("0412 345 678") == "9999 999 999"
    assert shape("+61 412 345 678") == "+99 999 999 999"
    assert shape("O'Brien") == "A'Aaaaa"
    assert shape("José!") == "Aaaa?"  # accented letters are letters; ! is not kept
    assert len(shape("x" * 100)) == 40


def test_inferred_types_match_what_silver_parses(small):
    found = {(t, c): p["inferred_type"] for t, c, _, p in profiles(small)}
    assert found[("bronze.crm_customers_raw", "dob")] == "date"
    assert found[("bronze.crm_customers_raw", "email")] == "string"
    assert found[("bronze.billing_accounts_raw", "opened")] == "date or timestamp (mixed formats)"
    assert found[("bronze.billing_invoices_raw", "amount_cents")] == "integer"
    assert found[("bronze.billing_invoices_raw", "paid_flag")] == "boolean"
    assert found[("bronze.usage_events_raw", "event_ts")] == "timestamp"


def test_no_raw_personal_value_reaches_a_prompt(small):
    model = load(ROOT / "semantic")
    template = read_template(ROOT / "semantic", "v1")
    for table, column, values, profile in profiles(small):
        assert only_shapes(profile), (table, column)
        prompt = build_prompt(template, model, table, column, profile)
        if column in PERSONAL.get(table, ()):
            leaked = {v for v in values if v and len(v.strip()) >= 5 and v.strip() in prompt}
            assert not leaked, f"{table}.{column} leaked {sorted(leaked)[:3]}"


def test_a_profile_with_a_raw_value_is_refused():
    model = load(ROOT / "semantic")
    profile = profile_values(["priya@example.com"])
    profile["masked_samples"] = ["priya@example.com"]
    with pytest.raises(ValueError, match="not shapes"):
        build_prompt(read_template(ROOT / "semantic", "v1"), model, "bronze.crm_customers_raw", "email", profile)


def test_prompt_lists_every_target_and_the_profile(small):
    model = load(ROOT / "semantic")
    _, _, _, profile = next(p for p in profiles(small) if p[1] == "email")
    prompt = build_prompt(read_template(ROOT / "semantic", "v1"), model, "bronze.crm_customers_raw", "email", profile)
    assert all(f"- {target}:" in prompt for target in model.targets())
    assert "column: email" in prompt and "source system: crm" in prompt
    assert "a.a.9@a.a" in prompt  # the collapsed shape of first.last.123@example.com
