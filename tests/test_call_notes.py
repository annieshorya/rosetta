"""Call notes: the generated text, the redaction rules, and the SQL that applies them."""

import re

import pytest

from rosetta import normalise as nz
from rosetta.generator.build import EPOCH
from rosetta.semantic.apply import desired_state
from semantic_fixtures import COLUMNS, ROOT, repo_model

SQL = (ROOT / "src" / "pipelines" / "call_notes.sql").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def people(full):
    """The customer record silver keeps, by key."""
    found = {}
    for r in full.feeds["crm_customers"]:
        found.setdefault(nz.customer_key(r["cust_id"]), r)
    return found


def test_the_truth_file_counts_the_notes(full):
    notes, truth = full.feeds["call_notes"], full.truth["call_notes"]
    assert len(notes) == truth["rows"] == 2_000
    assert len({n["note_no"] for n in notes}) == 2_000
    assert 600 < truth["rows_with_personal_data"] < 800
    assert all(count > 100 for count in truth["personal_data_by_kind"].values())
    assert "call_notes_raw" not in full.truth["expected"]["bronze_rows"]  # Snowflake and BigQuery check that block


def test_every_customer_about_to_leave_has_called(full):
    called = {nz.customer_key(n["cust_ref"]) for n in full.feeds["call_notes"]}
    assert set(full.truth["services"]["at_risk_customer_keys"]) <= called


def test_every_note_has_a_known_customer_and_a_time(full, people):
    for n in full.feeds["call_notes"]:
        assert nz.customer_key(n["cust_ref"]) in people
        logged = nz.parse_timestamp(n["logged_at"])
        assert logged > EPOCH and logged.date() <= full.config.as_of


def test_redaction_removes_every_detail_the_generator_put_in(full, people):
    changed = 0
    for n in full.feeds["call_notes"]:
        p = people[nz.customer_key(n["cust_ref"])]
        clean = nz.redact_note(n["note"], p["first_name"], p["last_name"], p["address_line"])
        changed += clean != n["note"]
        for value in (p["first_name"], p["last_name"], p["address_line"]):
            assert not re.search(rf"\b{re.escape(value)}\b", clean, re.IGNORECASE), clean
        assert "@" not in clean and not re.search(r"\d{3}[ -]?\d{3}|\d/\d", clean), clean
    # Every note with a detail in it changed, and the others only where a word happens to be the customer's name.
    injected = full.truth["call_notes"]["rows_with_personal_data"]
    assert injected <= changed <= injected * 1.05


def test_redaction_keeps_the_business_content():
    note = (
        "MIA was polite. Wants MOB-45, says INV-2026-000123 for $45.00 is wrong. "
        "Call +61 412 345 678 or m.li@example.com."
    )
    assert nz.redact_note(note, "Mia", "Li", "1 High St") == (
        "[name] was polite. Wants MOB-45, says INV-2026-000123 for $45.00 is wrong. Call [phone] or [email]"
        "."
    )


def test_a_note_about_an_unknown_customer_shows_nothing():
    assert nz.redact_note("Spoke to someone.", None, None, None) is None


def test_the_sql_uses_the_tested_patterns():
    for pattern in (nz.NOTE_EMAIL, nz.NOTE_MOBILE, nz.NOTE_DATE):
        assert f"r'{pattern}'" in SQL


def test_gold_has_the_redacted_text_only():
    gold = SQL.split("CREATE OR REFRESH MATERIALIZED VIEW gold.call_notes")[1]
    assert "n.redacted_note" in gold and "note_text" not in gold and "bronze." not in gold


def test_the_typed_text_is_hidden_until_reviewed_and_the_redacted_text_is_not():
    tags = desired_state(repo_model(), COLUMNS).column_tags
    assert tags[("bronze.call_notes_raw", "note")]["pii_category"] == "unreviewed"
    assert tags[("silver.call_note", "note_text")]["pii_category"] == "unreviewed"
    assert tags[("gold.call_notes", "redacted_note")]["pii"] == "false"
