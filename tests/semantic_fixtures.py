"""Shared test data for the Phase 2 tests."""

from pathlib import Path

from rosetta.semantic.model import SemanticModel, parse, read_yaml

ROOT = Path(__file__).resolve().parents[1]

# Columns of every user table in the deployed workspace (from information_schema, 15 Dec 2026).
COLUMNS = {
    "bronze.crm_customers_raw": [
        "cust_id", "first_name", "last_name", "email", "mobile", "dob", "address_line", "suburb", "state",
        "postcode", "signup_date", "segment", "status", "_rescued_data", "_source_file", "_ingested_at",
    ],
    "bronze.billing_accounts_raw": [
        "account_no", "client_ref", "plan_code", "msisdn", "acct_status", "opened",
        "_rescued_data", "_source_file", "_ingested_at",
    ],
    "bronze.billing_invoices_raw": [
        "invoice_no", "account_no", "amount_cents", "currency", "issue_date", "due_date", "paid_date",
        "paid_flag", "_rescued_data", "_source_file", "_ingested_at",
    ],
    "bronze.usage_events_raw": [
        "event_id", "msisdn", "event_ts", "event_type", "quantity", "unit",
        "_rescued_data", "_source_file", "_ingested_at",
    ],
    "bronze.call_notes_raw": [
        "note_no", "cust_ref", "logged_at", "channel", "note", "_rescued_data", "_source_file", "_ingested_at",
    ],
    "silver.customer": [
        "customer_key", "source_customer_id", "first_name", "last_name", "email", "mobile", "date_of_birth",
        "address_line", "suburb", "state", "postcode", "signup_date", "segment", "status",
        "_source_file", "_ingested_at",
    ],
    "silver.customer_conformed": [
        "customer_key", "source_customer_id", "first_name", "last_name", "email", "mobile", "date_of_birth",
        "address_line", "suburb", "state", "postcode", "signup_date", "segment", "status",
        "_source_file", "_ingested_at", "dedupe_key", "dedupe_rank", "survivor_customer_key",
    ],
    "silver.customer_key_check": ["customer_key", "key_count"],
    "silver.service": [
        "service_key", "account_no", "customer_key", "plan_code", "service_type", "msisdn", "status",
        "opened_at", "_source_file", "_ingested_at",
    ],
    "silver.invoice": [
        "invoice_id", "service_key", "customer_key", "amount_aud", "currency", "issue_date", "due_date",
        "paid_date", "is_paid", "_source_file", "_ingested_at",
    ],
    "silver.invoice_conformed": [
        "invoice_id", "service_key", "customer_key", "amount_aud", "currency", "issue_date", "due_date",
        "paid_date", "is_paid", "_source_file", "_ingested_at",
    ],
    "silver.usage_event": [
        "event_id", "msisdn", "service_key", "customer_key", "event_ts", "event_type", "quantity", "unit",
        "_source_file", "_ingested_at",
    ],
    "silver.usage_event_conformed": [
        "event_id", "msisdn", "service_key", "customer_key", "event_ts", "event_type", "quantity", "unit",
        "_source_file", "_ingested_at",
    ],
    "silver.quarantine": ["entity", "record_id", "failed_rules", "record", "_source_file", "_ingested_at"],
    # Added in Phase 6; the order follows call_notes.sql.
    "silver.call_note": [
        "note_id", "customer_key", "logged_at", "channel", "note_text", "redacted_note", "_source_file", "_ingested_at",
    ],
    "gold.call_notes": ["note_id", "customer_key", "state", "note_date", "channel", "redacted_note"],
    "gold.customer_360": [
        "customer_key", "first_name", "last_name", "email", "mobile", "date_of_birth", "state", "segment",
        "status", "signup_date", "tenure_months", "service_count", "active_service_count", "plan_codes",
        "billed_6m_aud", "avg_monthly_spend_aud", "late_payments_6m", "data_mb_30d", "data_mb_prev_30d",
        "as_of_date",
    ],
    # Added in Phase 3; the order follows gold.sql.
    "gold.customer_risk": [
        "customer_key", "state", "segment", "plan_codes", "avg_monthly_spend_aud", "data_mb_30d", "data_mb_prev_30d",
        "data_change_pct", "late_payments_6m", "as_of_date", "has_usage_drop", "pays_late", "risk_band",
    ],
    "gold.invoice_history": [
        "customer_key", "state", "invoice_id", "service_key", "plan_code", "issue_date", "due_date", "paid_date",
        "amount_aud", "payment_status", "as_of_date",
    ],
    "gold.monthly_revenue": ["revenue_month", "segment", "plan_code", "invoice_count", "customer_count", "revenue_aud"],
    "gold.usage_daily": [
        "service_key", "customer_key", "state", "usage_date", "data_mb", "voice_minutes", "sms_count", "event_count",
    ],
}


def model_doc() -> dict:
    return read_yaml(ROOT / "semantic" / "model.yaml")


def repo_model() -> SemanticModel:
    """The repository's model.yaml without mappings.yaml.

    mappings.yaml is data under review: a proposals pull request may leave it invalid on purpose until a
    person fixes it. `python -m rosetta.semantic validate` checks it in CI; unit tests must not depend on it.
    """
    return parse(model_doc(), None)


def answer_key_doc() -> dict:
    return read_yaml(ROOT / "eval" / "mapping_answer_key.yaml")


def perfect_mappings(approved_in: str = "pr-7") -> dict:
    """Mappings a flawless model would propose and a reviewer approve: the answer key's first choice."""
    return {
        "version": 1,
        "mappings": {
            table: {
                column: {
                    "maps_to": answer["maps_to"][0],
                    "description": f"Source column {column}.",
                    "pii": answer["pii"],
                    "approved_in": approved_in,
                }
                for column, answer in columns.items()
            }
            for table, columns in answer_key_doc()["columns"].items()
        },
    }
