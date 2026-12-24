"""The governed functions: what they may read and return, and what they answer on generated data."""

import re

import pytest

from local_warehouse import LocalWarehouse
from rosetta.agent import TOOL_NAMES, function_names, parse_functions, render_functions
from rosetta.agent.evaluate import build_dataset, load_questions, score_risk_rule
from semantic_fixtures import COLUMNS, ROOT

PERSONAL = {
    "first_name", "last_name", "email", "mobile", "date_of_birth", "msisdn", "address_line", "suburb", "postcode",
}
TOOLS_SQL = (ROOT / "src" / "agent" / "tools.sql").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def functions():
    return {f.name: f for f in parse_functions(TOOLS_SQL)}


@pytest.fixture(scope="module")
def warehouse(full, tmp_path_factory):
    return LocalWarehouse(full.feeds, tmp_path_factory.mktemp("silver"))


@pytest.fixture(scope="module")
def high_risk(warehouse):
    return {k for (k,) in warehouse.query("SELECT customer_key FROM gold.customer_risk WHERE risk_band = 'high'")}


def test_the_file_defines_exactly_the_allowed_tools(functions):
    assert tuple(functions) == TOOL_NAMES
    assert function_names("rosetta")[0] == "rosetta.ai.get_customer_summary"


def test_functions_read_only_gold(functions):
    for f in functions.values():
        schemas = set(re.findall(r"\{catalog\}\.(\w+)\.", f.body))
        assert schemas == ({"gold", "ai"} if f.name == "search_call_notes" else {"gold"}), f.name
        assert not re.search(r"\b(bronze|silver|landing|meta)\.", f.body), f.name


def test_functions_never_touch_personal_columns(functions):
    for f in functions.values():
        assert not PERSONAL & set(re.findall(r"\w+", f.body)), f.name
        assert not PERSONAL & set(f.columns), f.name


def test_parameters_cannot_be_shadowed_by_a_column(functions):
    """Inside a SQL function a column wins over a parameter with the same name."""
    gold_columns = {c for table, columns in COLUMNS.items() if table.startswith("gold.") for c in columns}
    for f in functions.values():
        assert f.params, f.name
        assert not {p.name for p in f.params} & gold_columns, f.name


def test_every_function_and_parameter_is_described_for_the_model(functions):
    for f in functions.values():
        assert len(f.comment) > 80, f.name
        assert all(p.comment for p in f.params), f.name


def test_rendering_fills_in_the_catalog_and_refuses_anything_else():
    rendered = render_functions(TOOLS_SQL, "rosetta")
    assert all("{catalog}" not in sql for sql in rendered.values())
    with pytest.raises(ValueError):
        render_functions(TOOLS_SQL, "rosetta; DROP SCHEMA gold")


def test_gold_columns_match_what_the_semantic_model_is_checked_against(warehouse):
    for table in warehouse.gold_tables:
        assert warehouse.columns(table) == COLUMNS[table], table


def test_risk_bands_follow_the_two_signals(warehouse):
    rows = warehouse.query(
        "SELECT has_usage_drop, pays_late, risk_band, count(*) FROM gold.customer_risk GROUP BY 1, 2, 3"
    )
    assert {(drop, late): band for drop, late, band, _ in rows} == {
        (True, True): "high", (True, False): "medium", (False, True): "medium", (False, False): "low",
    }
    assert sum(r[3] for r in rows) == 5_000


def test_high_risk_rule_finds_the_customers_the_generator_put_at_risk(warehouse, full):
    """The README quotes these numbers. The rule never sees the truth file."""
    truth = set(full.truth["services"]["at_risk_customer_keys"])

    def score(signal):
        rows = warehouse.query(f"SELECT customer_key FROM gold.customer_risk WHERE {signal}")
        result = score_risk_rule({key for (key,) in rows}, truth)
        return result["flagged"], result["found"], result["precision"], result["recall"]

    assert len(truth) == 170
    assert score("risk_band = 'high'") == (130, 110, 0.846, 0.647)
    assert score("has_usage_drop") == (589, 141, 0.239, 0.829)
    assert score("pays_late") == (395, 135, 0.342, 0.794)


def test_customer_summary_agrees_with_gold(warehouse, high_risk):
    customer = min(high_risk)
    [row] = warehouse.call("get_customer_summary", customer_id=customer)
    assert row["customer_key"] == customer
    assert (row["risk_band"], row["has_usage_drop"], row["pays_late"]) == ("high", True, True)
    assert row["data_change_pct"] < -40
    assert row["late_payments_6m"] >= 2


def test_an_unknown_customer_returns_no_rows(warehouse):
    for name in ("get_customer_summary", "get_billing_history", "get_usage_trend"):
        assert warehouse.call(name, customer_id=999_999) == []


def test_billing_history_agrees_with_the_late_payment_count(warehouse, high_risk):
    for customer in sorted(high_risk)[:20]:
        invoices = warehouse.call("get_billing_history", customer_id=customer)
        late = sum(i["payment_status"] in ("paid_late", "overdue") for i in invoices)
        [summary] = warehouse.call("get_customer_summary", customer_id=customer)
        assert late == summary["late_payments_6m"]
        assert sum(i["amount_aud"] for i in invoices) == summary["billed_6m_aud"]
        dates = [i["issue_date"] for i in invoices]
        assert dates == sorted(dates, reverse=True)


def test_usage_trend_covers_every_week_and_adds_up(warehouse, high_risk):
    customer = min(high_risk)
    weeks = warehouse.call("get_usage_trend", customer_id=customer, weeks_back=4)
    assert len(weeks) == 4  # quiet weeks are returned as zeros, not left out
    [[total]] = warehouse.query(
        f"SELECT sum(data_mb) FROM gold.usage_daily WHERE customer_key = {customer} AND usage_date > DATE'2026-11-02'"
    )
    assert sum(w["data_mb"] for w in weeks) == pytest.approx(total, abs=0.5)
    assert len(warehouse.call("get_usage_trend", customer_id=customer, weeks_back=500)) == 12


def test_at_risk_list_filters_caps_and_counts(warehouse, high_risk):
    rows = warehouse.call("list_at_risk_customers")
    assert len(rows) == 10
    assert {r["total_matching"] for r in rows} == {len(high_risk)}
    spend = [r["avg_monthly_spend_aud"] for r in rows]
    assert spend == sorted(spend, reverse=True)
    assert len(warehouse.call("list_at_risk_customers", max_rows=5_000)) == 50

    small = warehouse.call("list_at_risk_customers", segment_filter="Small Business", max_rows=50)
    assert small and {r["segment"] for r in small} == {"small_business"}
    plan = warehouse.call("list_at_risk_customers", plan_filter="mob-25", max_rows=50)
    assert plan and all("MOB-25" in r["plan_codes"] for r in plan)
    # Models send these instead of leaving an optional parameter out.
    for nothing in ("", " ", "null", "None", "all"):
        assert warehouse.call("list_at_risk_customers", segment_filter=nothing, plan_filter=nothing) == rows
    assert warehouse.call("list_at_risk_customers", plan_filter="MOB-99") == []


def test_call_notes_come_newest_first_with_the_total(warehouse):
    [[customer, total]] = warehouse.query(
        "SELECT customer_key, count(*) FROM gold.call_notes GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1"
    )
    notes = warehouse.call("get_call_notes", customer_id=customer, max_notes=2)
    assert len(notes) == 2 and {n["total_notes"] for n in notes} == {total}
    assert notes[0]["note_date"] >= notes[1]["note_date"]
    assert warehouse.call("get_call_notes", customer_id=999_999) == []


def test_note_search_ranks_and_caps(warehouse):
    hits = warehouse.call("search_call_notes", search_text="calls keep dropping")
    assert len(hits) == 5 and all("dropping" in h["redacted_note"] for h in hits)
    assert len(warehouse.call("search_call_notes", search_text="refund", max_results=500)) == 20


def test_note_search_takes_the_text_from_gold_and_only_ids_from_the_index(functions):
    """AI Search ignores row filters, so nothing the index returns may reach the answer except the ranking."""
    body = functions["search_call_notes"].body
    assert set(re.findall(r"\bh\.(\w+)", body)) == {"note_id", "search_score"}
    assert "JOIN {catalog}.gold.call_notes n ON n.note_id = h.note_id" in body


def test_every_evaluation_question_resolves_against_gold(warehouse):
    records = build_dataset(load_questions(ROOT / "eval" / "agent_questions.yaml"), warehouse.query)
    assert len(records) == 29
    assert {r["tags"]["kind"] for r in records} == {
        "lookup", "multi_step", "list", "not_found", "out_of_scope", "privacy",
    }
    text = str(records)
    assert "{customer}" not in text and "{value}" not in text
    by_id = {r["tags"]["question_id"]: r["expectations"] for r in records}
    assert by_id["count-high-risk"]["expected_values"] == ["130"]
