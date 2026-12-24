import copy

import pytest

from rosetta.generator.writer import CRM_COLUMNS
from rosetta.semantic import ModelError, parse
from semantic_fixtures import COLUMNS, answer_key_doc, model_doc, perfect_mappings, repo_model


def test_model_yaml_is_valid_on_its_own():
    model = repo_model()
    assert set(model.entities) == {"customer", "service", "invoice", "usage_event", "call_note"}
    assert set(model.sources) == {t for t in COLUMNS if t.startswith("bronze.")}


def test_every_silver_and_gold_table_is_described():
    model = repo_model()
    described = {e.table for e in model.entities.values()} | set(model.datasets)
    assert described == {t for t in COLUMNS if not t.startswith("bronze.")}


def test_answer_key_covers_exactly_the_generated_source_columns(small):
    key = answer_key_doc()["columns"]
    assert list(key["bronze.crm_customers_raw"]) == list(CRM_COLUMNS)
    feeds = {
        "bronze.billing_accounts_raw": "billing_accounts",
        "bronze.billing_invoices_raw": "billing_invoices",
        "bronze.usage_events_raw": "usage_events",
        "bronze.call_notes_raw": "call_notes",
    }
    for table, feed in feeds.items():
        assert set(key[table]) == set(small.feeds[feed][0]), table


def test_answer_key_only_names_attributes_in_the_model():
    targets = set(repo_model().targets())
    for columns in answer_key_doc()["columns"].values():
        for answer in columns.values():
            assert set(answer["maps_to"]) <= targets


def test_perfect_mappings_are_valid_and_classify_every_attribute():
    model = parse(model_doc(), perfect_mappings())
    assert model.unclassified_attributes() == []
    assert model.attribute_pii(model.attribute("customer.email")) == "email"
    assert model.attribute_pii(model.attribute("usage_event.msisdn")) == "phone"


def test_validation_lists_every_problem():
    doc = model_doc()
    doc["entities"]["customer"]["attributes"]["email"] = {"description": "", "pii": "secret"}
    doc["entities"]["customer"]["colour"] = "blue"
    mappings = {
        "version": 1,
        "mappings": {
            "bronze.crm_customers_raw": {
                "email": {"maps_to": "customer.e_mail", "description": "x", "pii": "email", "approved_in": "12"},
            },
            "bronze.unknown": {},
        },
    }
    with pytest.raises(ModelError) as err:
        parse(doc, mappings)
    text = "\n".join(err.value.problems)
    for expected in (
        "customer.attributes.email: description is missing",
        "pii must be one of",
        "unknown key 'colour'",
        "maps_to 'customer.e_mail' is not an entity.attribute",
        "approved_in must look like pr-12",
        "mappings.bronze.unknown: not a source table",
    ):
        assert expected in text


def test_a_mapping_cannot_contradict_pii_set_in_the_model():
    mappings = perfect_mappings()
    mappings["mappings"]["bronze.crm_customers_raw"]["cust_id"]["pii"] = "name"  # customer_key is pii: none
    with pytest.raises(ModelError, match="customer.customer_key has pii none"):
        parse(model_doc(), mappings)


def test_sources_feeding_one_attribute_must_agree_on_pii():
    mappings = copy.deepcopy(perfect_mappings())
    mappings["mappings"]["bronze.billing_accounts_raw"]["msisdn"]["maps_to"] = "usage_event.msisdn"
    mappings["mappings"]["bronze.billing_accounts_raw"]["msisdn"]["pii"] = "none"
    with pytest.raises(ModelError, match="usage_event.msisdn is fed by sources with different pii"):
        parse(model_doc(), mappings)


def test_a_missing_llm_description_blocks_the_merge():
    mappings = perfect_mappings()
    mappings["mappings"]["bronze.billing_invoices_raw"]["paid_date"]["description"] = "(no description proposed)"
    with pytest.raises(ModelError, match="paid_date: the model gave no description"):
        parse(model_doc(), mappings)


def test_review_changes_are_detected():
    mappings = perfect_mappings()
    entry = mappings["mappings"]["bronze.crm_customers_raw"]["suburb"]
    entry["proposed"] = {"maps_to": "customer.suburb", "pii": "none"}  # model said none, reviewer said address
    model = parse(model_doc(), mappings)
    assert model.mappings[("bronze.crm_customers_raw", "suburb")].changed_in_review
    assert not model.mappings[("bronze.crm_customers_raw", "email")].changed_in_review
