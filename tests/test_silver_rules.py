"""Run the silver rules in plain Python (rosetta.normalise) over generated data.

This checks two things without Spark: every value the generator writes can be parsed by the
pipeline's rules, and the truth file's expected counts are what those rules produce.
"""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from rosetta import normalise as nz


def silver_customers(rows):
    conformed = []
    for row in rows:
        key = nz.customer_key(row["cust_id"])
        email, dob = nz.email(row["email"]), nz.parse_date(row["dob"])
        dedupe_key = f"{email}|{dob}" if email and dob else f"key:{key}"
        conformed.append({"key": key, "email": email, "dob": dob, "row": row, "dedupe_key": dedupe_key,
                          "signup": nz.parse_date(row["signup_date"])})

    groups = defaultdict(list)
    for record in conformed:
        groups[record["dedupe_key"]].append(record)
    survivors, quarantine = [], Counter()
    for group in groups.values():
        group.sort(key=lambda r: (r["key"] is None, r["key"] or 0))
        quarantine["customer:duplicate"] += len(group) - 1
        survivors.append(group[0])

    silver = []
    for record in survivors:
        failed = []
        if record["key"] is None:
            failed.append("customer:customer_key_not_null")
        if record["signup"] is not None and record["signup"] > date.today():
            failed.append("customer:signup_not_in_future")
        quarantine.update(failed)
        if not failed:
            silver.append(record)
    return conformed, silver, quarantine


def services_by(accounts):
    by_key, by_msisdn = {}, {}
    for row in accounts:
        service_key = int(nz.trim(row["account_no"]))
        customer = nz.customer_key(row["client_ref"])
        by_key[service_key] = customer
        msisdn = nz.e164_au(row["msisdn"])
        if msisdn:
            by_msisdn[msisdn] = (service_key, customer)
    return by_key, by_msisdn


def silver_invoices(rows, services):
    silver, quarantine = [], Counter()
    for row in rows:
        invoice_id = nz.trim(row["invoice_no"]) or None
        amount = Decimal(nz.trim(row["amount_cents"])) / 100
        customer = services.get(int(nz.trim(row["account_no"])))
        failed = []
        if invoice_id is None:
            failed.append("invoice:invoice_id_not_null")
        if amount < 0:
            failed.append("invoice:amount_non_negative")
        if customer is None:
            failed.append("invoice:invoice_has_known_customer")
        quarantine.update(failed)
        if not failed:
            silver.append({**row, "customer": customer, "amount_aud": amount})
    return silver, quarantine


def silver_usage(rows, by_msisdn):
    now = datetime.now(timezone.utc) + timedelta(minutes=5)
    silver, quarantine = [], Counter()
    for row in rows:
        ts = nz.parse_timestamp(row["event_ts"])
        quantity = nz.quantity_in_standard_unit(row["quantity"], row["unit"])
        failed = []
        if ts is None:
            failed.append("usage_event:event_ts_not_null")
        if ts is not None and ts > now:
            failed.append("usage_event:event_ts_not_in_future")
        if quantity is None or quantity < 0:
            failed.append("usage_event:quantity_non_negative")
        quarantine.update(failed)
        if not failed:
            service = by_msisdn.get(nz.e164_au(row["msisdn"]), (None, None))
            silver.append({"ts": ts, "type": nz.event_type(row["event_type"]), "quantity": quantity,
                           "customer": service[1]})
    return silver, quarantine


@pytest.fixture(params=["small", "full"])
def dataset(request):
    return request.getfixturevalue(request.param)


def test_silver_and_quarantine_counts_match_the_truth_file(dataset):
    feeds, expected = dataset.feeds, dataset.truth["expected"]
    by_key, by_msisdn = services_by(feeds["billing_accounts"])

    conformed, customers, q_customers = silver_customers(feeds["crm_customers"])
    invoices, q_invoices = silver_invoices(feeds["billing_invoices"], by_key)
    usage, q_usage = silver_usage(feeds["usage_events"], by_msisdn)

    assert len(customers) == expected["silver_rows"]["customer"]
    assert len(invoices) == expected["silver_rows"]["invoice"]
    assert len(usage) == expected["silver_rows"]["usage_event"]
    assert dict(q_customers + q_invoices + q_usage) == expected["quarantine_rows_by_rule"]
    # Nothing lost: every conformed customer row is in silver or quarantine.
    assert len(conformed) == len(customers) + sum(q_customers.values())


def test_silver_customers_are_exactly_the_real_customers(dataset):
    _, customers, _ = silver_customers(dataset.feeds["crm_customers"])
    assert sorted(r["key"] for r in customers) == list(range(1, dataset.config.n_customers + 1))


def test_warning_counts_match_the_truth_file(dataset):
    feeds, warnings = dataset.feeds, dataset.truth["expected"]["warning_failures"]
    by_key, by_msisdn = services_by(feeds["billing_accounts"])
    _, customers, _ = silver_customers(feeds["crm_customers"])
    invoices, _ = silver_invoices(feeds["billing_invoices"], by_key)
    usage, _ = silver_usage(feeds["usage_events"], by_msisdn)

    assert sum(not nz.is_valid_email(r["email"]) for r in customers) == warnings["valid_email"]
    assert sum(nz.trim(r["currency"]).upper() != "AUD" for r in invoices) == warnings["currency_accepted"]
    assert sum(r["type"] not in ("DATA", "VOICE", "SMS") for r in usage) == warnings["event_type_accepted"]


def test_every_clean_value_parses(small):
    _, customers, _ = silver_customers(small.feeds["crm_customers"])
    for record in customers:
        row = record["row"]
        assert record["dob"] and record["signup"]
        assert nz.e164_au(row["mobile"]), row["mobile"]
        assert nz.segment(row["segment"]) and nz.status(row["status"])

    for row in small.feeds["billing_accounts"]:
        assert nz.parse_epoch_or_date(row["opened"]) is not None
        assert nz.account_status(row["acct_status"])

    by_key, _ = services_by(small.feeds["billing_accounts"])
    invoices, _ = silver_invoices(small.feeds["billing_invoices"], by_key)
    for row in invoices:
        assert nz.parse_date(row["issue_date"]) and nz.parse_date(row["due_date"])
        assert nz.is_paid(row["paid_flag"]) is not None


def test_billing_refers_only_to_real_customers(small):
    keys = {nz.customer_key(r["client_ref"]) for r in small.feeds["billing_accounts"]}
    assert keys <= set(range(1, small.config.n_customers + 1))


def test_at_risk_customers_show_the_churn_signal(full):
    by_key, by_msisdn = services_by(full.feeds["billing_accounts"])
    usage, _ = silver_usage(full.feeds["usage_events"], by_msisdn)
    as_of = max(r["ts"] for r in usage).date()

    recent, previous = Counter(), Counter()
    for r in usage:
        if r["type"] != "DATA":
            continue
        age = (as_of - r["ts"].date()).days
        if age < 30:
            recent[r["customer"]] += r["quantity"]
        elif age < 60:
            previous[r["customer"]] += r["quantity"]

    def median_ratio(customers):
        ratios = sorted(recent[c] / previous[c] for c in customers if previous[c])
        return ratios[len(ratios) // 2]

    at_risk = set(full.truth["services"]["at_risk_customer_keys"])
    others = {c for c in previous if c not in at_risk}
    assert median_ratio(at_risk) < 0.6  # usage drops by more than 40%
    assert median_ratio(others) > 0.8
