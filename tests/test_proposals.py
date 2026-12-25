import json

from rosetta.semantic import parse
from rosetta.semantic.evaluate import load_answer_key, score
from rosetta.semantic.model import read_yaml
from rosetta.semantic.proposals import (
    better_answer,
    dump,
    merge,
    parse_response,
    pr_body,
    proposals_doc,
    set_pr_number,
)
from semantic_fixtures import ROOT, model_doc, repo_model

TARGETS = set(repo_model().targets())


def answer(**fields):
    base = {"target": "customer.email", "description": "Contact email.", "pii_category": "email",
            "confidence": 0.95, "rationale": "Looks like an email."}
    return json.dumps(base | fields)


def proposal(table="bronze.crm_customers_raw", column="email", **fields):
    p = parse_response(answer(**fields), TARGETS)
    return p | {"table": table, "column": column, "model": "llama", "prompt_version": "v1", "run_id": "42"}


def test_parse_plain_and_wrapped_answers():
    assert parse_response(answer(), TARGETS)["target"] == "customer.email"
    wrapped = json.dumps({"proposal": json.loads(answer())})
    assert parse_response(wrapped, TARGETS) == parse_response(answer(), TARGETS)


def test_targets_are_normalised_but_never_invented():
    assert parse_response(answer(target="Customer.Email"), TARGETS)["target"] == "customer.email"
    bad = parse_response(answer(target="customer.e-mail address"), TARGETS)
    assert bad["target"] == "unmapped"
    assert bad["target_raw"] == "customer.e-mail address"
    assert "not in the model" in bad["problems"][0]


def test_problems_are_reported_not_hidden():
    p = parse_response(json.dumps({"target": "customer.email", "pii_category": "contact"}), TARGETS)
    assert p["confidence"] is None and p["pii_category"] == ""
    assert any("pii_category 'contact' is not one of" in x for x in p["problems"])
    assert "confidence is missing" in p["problems"] and "description is missing" in p["problems"]
    garbage = parse_response("not json", TARGETS)
    assert garbage["problems"][0] == "response is not JSON"
    assert garbage["target"] == "unmapped" and len(garbage["problems"]) == 5


def test_a_garbled_category_is_read_only_when_unambiguous():
    # What Llama 3.3 70B returned for two invoice date columns on the first real run.
    p = parse_response('{"target": "invoice.due_date", "pii_category": "none\', "}', TARGETS)
    assert p["target"] == "invoice.due_date" and p["pii_category"] == "none"
    assert "pii_category \"none', \" was malformed and read as none" in p["problems"]
    assert parse_response(answer(pii_category="email or phone"), TARGETS)["pii_category"] == ""


def test_a_second_answer_is_used_only_when_it_is_better():
    first = {"pii_category": "email", "problems": ["description is missing", "confidence is missing"]}
    second = better_answer(first, {"pii_category": "email", "problems": []})
    assert second["problems"] == ["the first answer was incomplete, so the model was asked twice"]
    assert better_answer(first, {"pii_category": "none", "problems": ["a", "b"]}) is first


def test_merge_adds_new_columns_and_keeps_approved_ones():
    approved = {"version": 1, "mappings": {"bronze.crm_customers_raw": {"email": {
        "maps_to": "customer.email", "description": "Approved.", "pii": "email", "approved_in": "pr-3"}}}}
    found = [proposal(), proposal(column="mobile", target="customer.mobile", pii_category="phone")]
    doc, added, skipped = merge(approved, found)
    columns = doc["mappings"]["bronze.crm_customers_raw"]
    assert columns["email"]["approved_in"] == "pr-3"
    assert columns["mobile"]["approved_in"] == "pending"
    assert columns["mobile"]["proposed"]["confidence"] == 0.95
    assert [p["column"] for p in added] == ["mobile"] and [p["column"] for p in skipped] == ["email"]
    parse(model_doc(), doc)  # what the exporter writes is a valid model

    doc, added, _ = merge(approved, found, include_approved=True)
    assert doc["mappings"]["bronze.crm_customers_raw"]["email"]["approved_in"] == "pending"


def test_yaml_round_trip_and_pr_number(tmp_path):
    doc, _, _ = merge({}, [proposal()])
    text = set_pr_number(dump(doc, "# header\n"), 12)
    path = tmp_path / "mappings.yaml"
    path.write_text(text, encoding="utf-8")
    assert read_yaml(path)["mappings"]["bronze.crm_customers_raw"]["email"]["approved_in"] == "pr-12"
    assert text.startswith("# header\n")


def test_pr_body_flags_what_needs_a_human():
    shaky = proposal(column="suburb", target="customer.suburb", pii_category="none", confidence=0.4)
    found = [proposal(), shaky]
    result = score(found, load_answer_key(ROOT / "eval" / "mapping_answer_key.yaml"))
    body = pr_body("42", found, [], result, ["customer.state"])
    attention = body.split("### Needs attention")[1].split("###")[0]
    assert "suburb" in attention and "email" not in attention
    assert "Proposed as personal data (1)" in body
    assert "PII columns flagged (recall): 1 of 11" in body
    assert "customer.state" in body


def test_raw_proposals_file_keeps_the_answers():
    doc = proposals_doc("42", [proposal()])
    assert doc["run_id"] == "42" and doc["model"] == "llama"
    assert doc["proposals"][0]["target"] == "customer.email"
