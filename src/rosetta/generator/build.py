"""Build the AcmeTel source data and a truth file describing every injected problem.

Randomness comes only from ``random.Random.random()``. Python guarantees that sequence for a given
seed across versions, so the same seed gives byte-identical files on a laptop, in GitHub Actions
and on Databricks serverless (ADR 003). Each part of the data has its own random stream, so
changing one feed later does not change the others.
"""

from __future__ import annotations

import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import TypeVar

from rosetta import __version__
from rosetta.generator import reference as ref
from rosetta.generator.config import GeneratorConfig, problem_count
from rosetta.generator.notes import build_notes

T = TypeVar("T")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class Rng:
    """Deterministic helpers built on ``random()`` alone."""

    def __init__(self, seed: int, stream: str) -> None:
        self._random = random.Random(f"rosetta:{seed}:{stream}").random

    def random(self) -> float:
        return self._random()

    def chance(self, probability: float) -> bool:
        return self._random() < probability

    def randint(self, low: int, high: int) -> int:
        return low + int(self._random() * (high - low + 1))

    def choice(self, items: Sequence[T]) -> T:
        return items[int(self._random() * len(items))]

    def weighted(self, options: Sequence[tuple[T, float]]) -> T:
        point = self._random() * sum(weight for _, weight in options)
        for value, weight in options:
            point -= weight
            if point < 0:
                return value
        return options[-1][0]

    def date_between(self, start: date, end: date) -> date:
        return start + timedelta(days=self.randint(0, (end - start).days))

    def pick(self, n: int, k: int) -> list[int]:
        """k distinct indices from range(n), ascending."""
        k = min(k, n)
        pool = list(range(n))
        for i in range(k):
            j = i + int(self._random() * (n - i))
            pool[i], pool[j] = pool[j], pool[i]
        return sorted(pool[:k])

    def uuid(self) -> str:
        digits = "".join(f"{int(self._random() * 2**32):08x}" for _ in range(4))
        return f"{digits[0:8]}-{digits[8:12]}-4{digits[13:16]}-{digits[16:20]}-{digits[20:32]}"


@dataclass
class Person:
    key: int
    first_name: str
    last_name: str
    email: str
    date_of_birth: date
    address_line: str
    suburb: str
    state: str
    postcode: str
    signup_date: date
    segment: str
    status: str
    mobile: str = ""


@dataclass
class Service:
    account_no: int
    customer_key: int
    plan_code: str
    msisdn: str | None
    status: str  # OPEN, SUSP or CLOSED
    opened: date
    closed_on: date | None

    @property
    def is_mobile(self) -> bool:
        return self.msisdn is not None


@dataclass
class Dataset:
    config: GeneratorConfig
    feeds: dict[str, list[dict]]
    truth: dict = field(default_factory=dict)


# ------------------------------------------------------------------------------- formatting ----


def mobile_number(index: int) -> str:
    """A unique Australian mobile number (04xxxxxxxx) for each index below 10^8."""
    return "04" + f"{(12_345_678 + index * 7_919_113) % 100_000_000:08d}"


def to_e164(local: str) -> str:
    return "+61" + local[1:]


def messy_mobile(local: str, rng: Rng) -> str:
    digits = local[2:]
    return rng.weighted(
        (
            (f"04{digits[:2]} {digits[2:5]} {digits[5:]}", 0.35),
            (to_e164(local), 0.30),
            (local, 0.25),
            (f"+61 4{digits[:2]} {digits[2:5]} {digits[5:]}", 0.10),
        )
    )


def messy_email(email: str, rng: Rng) -> str:
    """The same address, written the way people type it. lower(trim()) recovers the original."""
    local, domain = email.split("@")
    style = rng.weighted((("plain", 0.60), ("capitalised", 0.25), ("padded", 0.15)))
    if style == "capitalised":
        return ".".join(part.capitalize() for part in local.split(".")) + "@" + domain.capitalize()
    if style == "padded":
        return f" {email} "
    return email


def broken_email(email: str, rng: Rng) -> str:
    local, domain = email.split("@")
    if rng.chance(0.5):
        return local + domain  # missing @
    return local + "@" + domain.split(".")[0]  # missing top-level domain


def iso_date(value: date) -> str:
    return value.isoformat()


def au_date(value: date) -> str:
    return value.strftime("%d/%m/%Y")


def epoch_ms(moment: datetime) -> int:
    return (moment - EPOCH) // timedelta(seconds=1) * 1000


def midnight(value: date) -> datetime:
    return datetime.combine(value, time(), tzinfo=timezone.utc)


def iso_timestamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def mixed_date(value: date, rng: Rng, other_rate: float) -> str:
    return au_date(value) if rng.chance(other_rate) else iso_date(value)


def scatter(rng: Rng, base: list[dict], extras: list[dict]) -> list[dict]:
    """Insert extras at random positions in base, keeping the order of base."""
    positions = sorted((rng.randint(0, len(base)), i) for i in range(len(extras)))
    out: list[dict] = []
    start = 0
    for position, i in positions:
        out.extend(base[start:position])
        start = position
        out.append(extras[i])
    out.extend(base[start:])
    return out


# ------------------------------------------------------------------------------- people --------


def build_people(config: GeneratorConfig) -> list[Person]:
    rng = Rng(config.seed, "people")
    latest_signup = config.as_of - timedelta(days=60)
    people = []
    for key in range(1, config.n_customers + 1):
        first = rng.choice(ref.FIRST_NAMES)
        last = rng.choice(ref.LAST_NAMES)
        suburb, state, postcode = rng.choice(ref.SUBURBS)
        local_part = f"{first}.{last.replace(chr(39), '')}.{key}".lower()
        people.append(
            Person(
                key=key,
                first_name=first,
                last_name=last,
                email=f"{local_part}@{rng.choice(ref.EMAIL_DOMAINS)}",
                date_of_birth=rng.date_between(date(1950, 1, 1), date(2005, 12, 31)),
                address_line=f"{rng.randint(1, 250)} {rng.choice(ref.STREETS)}",
                suburb=suburb,
                state=state,
                postcode=postcode,
                signup_date=rng.date_between(date(2019, 1, 1), latest_signup),
                segment=rng.weighted((("consumer", 0.85), ("small_business", 0.15))),
                status=rng.weighted((("active", 0.92), ("inactive", 0.08))),
            )
        )
    return people


def build_services(config: GeneratorConfig, people: list[Person]) -> list[Service]:
    rng = Rng(config.seed, "services")
    latest_open = config.as_of - timedelta(days=45)
    services: list[Service] = []
    for person in people:
        for _ in range(rng.weighted(((1, 0.80), (2, 0.17), (3, 0.03)))):
            index = len(services)
            plan = rng.weighted(ref.PLAN_WEIGHTS)
            opened = rng.date_between(person.signup_date, latest_open)
            status = rng.weighted((("OPEN", 0.90), ("SUSP", 0.03), ("CLOSED", 0.07)))
            closed_on = None
            if status == "CLOSED":
                closed_on = rng.date_between(min(opened + timedelta(days=60), config.as_of), config.as_of)
            services.append(
                Service(
                    account_no=100_001 + index,
                    customer_key=person.key,
                    plan_code=plan,
                    msisdn=mobile_number(index) if ref.PLANS[plan][0] == "mobile" else None,
                    status=status,
                    opened=opened,
                    closed_on=closed_on,
                )
            )
    # Contact mobile: the customer's first mobile service, or a separate number.
    first_mobile: dict[int, str] = {}
    for service in services:
        if service.msisdn and service.customer_key not in first_mobile:
            first_mobile[service.customer_key] = service.msisdn
    for person in people:
        person.mobile = first_mobile.get(person.key, mobile_number(5_000_000 + person.key))
    return services


def choose_at_risk(config: GeneratorConfig, services: list[Service]) -> set[int]:
    """Customers with an open mobile service whose usage will drop and who will pay late."""
    rng = Rng(config.seed, "at_risk")
    candidates = sorted({s.customer_key for s in services if s.is_mobile and s.status == "OPEN"})
    picked = rng.pick(len(candidates), round(config.at_risk_rate * len(candidates)))
    return {candidates[i] for i in picked}


# ------------------------------------------------------------------------------- CRM -----------


def crm_row(person: Person, rng: Rng, config: GeneratorConfig, **overrides) -> dict:
    segment = ref.SEGMENT_CODES[person.segment]
    if rng.chance(config.code_variant_rate):
        segment = rng.choice(ref.SEGMENT_VARIANTS[person.segment])
    status = ref.STATUS_CODES[person.status]
    if rng.chance(config.code_variant_rate):
        status = rng.choice(ref.STATUS_VARIANTS[person.status])
    row = {
        "cust_id": f"CUST-{person.key:06d}",
        "first_name": person.first_name,
        "last_name": person.last_name,
        "email": messy_email(person.email, rng),
        "mobile": messy_mobile(person.mobile, rng),
        "dob": mixed_date(person.date_of_birth, rng, config.mixed_date_format_rate),
        "address_line": person.address_line,
        "suburb": person.suburb,
        "state": person.state,
        "postcode": person.postcode,
        "signup_date": mixed_date(person.signup_date, rng, config.mixed_date_format_rate),
        "segment": segment,
        "status": status,
    }
    row.update(overrides)
    return row


def junk_person(rng: Rng, key: int, tag: str, signup: date) -> Person:
    first = rng.choice(ref.FIRST_NAMES)
    last = rng.choice(ref.LAST_NAMES)
    suburb, state, postcode = rng.choice(ref.SUBURBS)
    return Person(
        key=key,
        first_name=first,
        last_name=last,
        email=f"{first}.{last.replace(chr(39), '')}.{tag}@example.com".lower(),
        date_of_birth=rng.date_between(date(1950, 1, 1), date(2005, 12, 31)),
        address_line=f"{rng.randint(1, 250)} {rng.choice(ref.STREETS)}",
        suburb=suburb,
        state=state,
        postcode=postcode,
        signup_date=signup,
        segment="consumer",
        status="active",
        mobile=mobile_number(9_000_000 + key),
    )


def build_crm(config: GeneratorConfig, people: list[Person]) -> tuple[list[dict], dict]:
    rng = Rng(config.seed, "crm")
    n = len(people)
    by_signup = sorted(people, key=lambda p: (p.signup_date, p.key))

    invalid_keys = {people[i].key for i in rng.pick(n, problem_count(config.invalid_email_rate, n))}
    clean = []
    for person in by_signup:
        row = crm_row(person, rng, config)
        if person.key in invalid_keys:
            row["email"] = broken_email(person.email, rng)
        clean.append(row)

    # The same person entered again under a new id, later, with the details typed differently.
    candidates = [p for p in people if p.key not in invalid_keys]
    rekeyed, rekeyed_truth = [], []
    for i, idx in enumerate(rng.pick(len(candidates), problem_count(config.rekeyed_duplicate_rate, n))):
        person = candidates[idx]
        new_key = n + 1 + i
        later = min(person.signup_date + timedelta(days=rng.randint(30, 400)), config.as_of - timedelta(days=1))
        rekeyed.append(
            crm_row(
                person,
                rng,
                config,
                cust_id=f"CUST-{new_key:06d}",
                signup_date=mixed_date(later, rng, config.mixed_date_format_rate),
            )
        )
        rekeyed_truth.append({"cust_id": f"CUST-{new_key:06d}", "duplicate_of_customer_key": person.key})

    # Junk rows: a missing id, or a signup date in the future. Each breaks exactly one rule.
    null_key_rows = []
    for i in range(problem_count(config.bad_value_rate, n)):
        signup = rng.date_between(date(2020, 1, 1), date(2025, 12, 31))
        person = junk_person(rng, 800_001 + i, f"n{i}", signup)  # the key is only used for a phone number
        null_key_rows.append(crm_row(person, rng, config, cust_id=rng.choice(("", "CUST-"))))
    future_rows, future_ids = [], []
    for i in range(problem_count(config.bad_value_rate, n)):
        key = 900_001 + i
        person = junk_person(rng, key, f"f{i}", rng.date_between(date(2030, 1, 1), date(2030, 12, 31)))
        future_rows.append(crm_row(person, rng, config))
        future_ids.append(f"CUST-{key:06d}")

    rows = scatter(rng, clean, rekeyed + null_key_rows + future_rows)

    # Records from the first batch delivered again in a later file.
    first_batch = clean[: max(1, len(clean) // config.n_batches)]
    redelivered_idx = rng.pick(len(first_batch), problem_count(config.redelivered_rate, n))
    redelivered = [dict(first_batch[i]) for i in redelivered_idx]
    rows.extend(redelivered)

    truth = {
        "true_customer_count": n,
        "rekeyed_duplicates": rekeyed_truth,
        "redelivered_cust_ids": [row["cust_id"] for row in redelivered],
        "invalid_email_customer_keys": sorted(invalid_keys),
        "missing_id_rows": len(null_key_rows),
        "future_signup_cust_ids": future_ids,
    }
    return rows, truth


# ------------------------------------------------------------------------------- billing -------


def build_accounts(config: GeneratorConfig, services: list[Service]) -> list[dict]:
    rng = Rng(config.seed, "accounts")
    rows = []
    for service in services:
        client_ref = f"C{service.customer_key}" if rng.chance(0.6) else f"c-{service.customer_key:06d}"
        plan_code = service.plan_code.lower() if rng.chance(config.code_variant_rate / 2) else service.plan_code
        msisdn = None
        if service.msisdn:
            msisdn = to_e164(service.msisdn) if rng.chance(0.8) else service.msisdn
        opened_style = rng.weighted((("epoch", 0.60), ("au", 0.25), ("iso", 0.15)))
        if opened_style == "epoch":
            opened: int | str = epoch_ms(midnight(service.opened))
        elif opened_style == "au":
            opened = au_date(service.opened)
        else:
            opened = iso_date(service.opened)
        rows.append(
            {
                "account_no": service.account_no,
                "client_ref": client_ref,
                "plan_code": plan_code,
                "msisdn": msisdn,
                "acct_status": service.status,
                "opened": opened,
            }
        )
    return rows


def add_billing_email(config: GeneratorConfig, services: list[Service], people: list[Person], rows: list[dict]) -> int:
    """Schema drift: accounts in the last batch carry a field billing never sent before. No other value changes."""
    rng = Rng(config.seed, "billing_email")
    email = {person.key: person.email for person in people}
    count = len(rows) // config.n_batches
    for service, row in list(zip(services, rows, strict=True))[len(rows) - count :]:
        row["billing_email"] = messy_email(email[service.customer_key], rng) if rng.chance(0.9) else None
    return count


def month_starts(first: date, last: date) -> list[date]:
    months, current = [], date(first.year, first.month, 1)
    while current <= last:
        months.append(current)
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
    return months


def build_invoices(
    config: GeneratorConfig, services: list[Service], at_risk: set[int]
) -> tuple[list[dict], dict]:
    rng = Rng(config.seed, "invoices")
    six_months_ago = config.as_of - timedelta(days=183)
    drafts = []
    for service in services:
        price = ref.PLANS[service.plan_code][1]
        issue_day = 1 + service.account_no % 28
        last_day = service.closed_on or config.as_of
        for month in month_starts(max(config.invoice_start, service.opened), config.as_of):
            issue = month.replace(day=issue_day)
            if issue <= service.opened or issue > last_day:
                continue
            amount = price + (rng.randint(100, 2500) if rng.chance(0.2) else 0)
            due = issue + timedelta(days=14)
            late_chance = 0.45 if service.customer_key in at_risk and issue > six_months_ago else 0.06
            if rng.chance(late_chance):
                paid: date | None = due + timedelta(days=rng.randint(1, 30))
            else:
                paid = due - timedelta(days=rng.randint(0, 12))
            if paid > config.as_of:
                paid = None
            drafts.append((issue, service.account_no, amount, due, paid))

    drafts.sort(key=lambda d: (d[0], d[1]))
    clean = []
    for seq, (issue, account_no, amount, due, paid) in enumerate(drafts, start=1):
        fmt = au_date if rng.chance(1 - config.mixed_date_format_rate) else iso_date
        if rng.chance(0.6):
            paid_flag: str | bool = "Y" if paid else "N"
        else:
            paid_flag = paid is not None
        clean.append(
            {
                "invoice_no": f"INV-{issue.year}-{seq:06d}",
                "account_no": account_no,
                "amount_cents": amount,
                "currency": "aud" if rng.chance(0.15) else "AUD",
                "issue_date": fmt(issue),
                "due_date": fmt(due),
                "paid_date": fmt(paid) if paid else None,
                "paid_flag": paid_flag,
            }
        )

    n = len(clean)
    # Junk rows, each breaking exactly one rule.
    missing_id = []
    for _ in range(problem_count(config.bad_value_rate, n)):
        row = dict(rng.choice(clean), currency="AUD")
        row["invoice_no"] = rng.choice(("", None))
        missing_id.append(row)
    negative, negative_ids = [], []
    for i in range(problem_count(config.bad_value_rate, n)):
        row = dict(rng.choice(clean), currency="AUD")
        row["invoice_no"] = f"INV-2026-{900_001 + i:06d}"
        row["amount_cents"] = -rng.randint(100, 5000)
        negative.append(row)
        negative_ids.append(row["invoice_no"])
    orphans, orphan_ids = [], []
    for i in range(problem_count(config.orphan_invoice_rate, n)):
        row = dict(rng.choice(clean), currency="AUD")
        row["invoice_no"] = f"INV-2026-{950_001 + i:06d}"
        row["account_no"] = 990_001 + i
        orphans.append(row)
        orphan_ids.append(row["invoice_no"])

    # Real invoices with the wrong currency code: kept, but flagged by a warning.
    non_aud_ids = []
    for i in rng.pick(n, problem_count(config.non_aud_currency_rate, n)):
        clean[i]["currency"] = "USD"
        non_aud_ids.append(clean[i]["invoice_no"])

    rows = scatter(rng, clean, missing_id + negative + orphans)
    truth = {
        "clean_invoice_count": n,
        "missing_id_rows": len(missing_id),
        "negative_amount_invoice_ids": negative_ids,
        "orphan_invoice_ids": orphan_ids,
        "non_aud_invoice_ids": non_aud_ids,
    }
    return rows, truth


# ------------------------------------------------------------------------------- usage ---------


def build_usage(config: GeneratorConfig, services: list[Service], at_risk: set[int]) -> tuple[list[dict], dict]:
    rng = Rng(config.seed, "usage")
    window_start = config.as_of - timedelta(days=config.usage_days - 1)
    recent_start = config.as_of - timedelta(days=29)

    active = []
    for service in services:
        if not service.is_mobile:
            continue
        start = max(window_start, service.opened + timedelta(days=1))
        end = min(config.as_of, service.closed_on or config.as_of)
        if start <= end:
            active.append((service, start, end))
    mean = config.usage_events_target / max(1, len(active))

    drafts = []
    for service, start, end in active:
        days = (end - start).days + 1
        expected = mean * days / config.usage_days
        count = rng.randint(int(expected * 0.5), int(expected * 1.5))
        for _ in range(count):
            moment = midnight(start) + timedelta(seconds=rng.randint(0, days * 86_400 - 1))
            if service.customer_key in at_risk and moment.date() >= recent_start and not rng.chance(0.3):
                continue  # at-risk customers use far less in the last 30 days
            event_type = rng.weighted((("DATA", 0.5), ("VOICE", 0.3), ("SMS", 0.2)))
            if event_type == "DATA":
                quantity, unit = rng.randint(1, 1500), "MB"
                if rng.chance(config.kb_unit_rate):
                    quantity, unit = quantity * 1024, "KB"
            elif event_type == "VOICE":
                quantity, unit = rng.randint(5, 1800), "sec"
            else:
                quantity, unit = 1, "count"
            raw_type = event_type
            if rng.chance(config.code_variant_rate):
                raw_type = rng.choice(ref.EVENT_TYPE_VARIANTS[event_type])
            drafts.append(
                (
                    moment,
                    {
                        "event_id": rng.uuid(),
                        "msisdn": to_e164(service.msisdn) if rng.chance(0.7) else service.msisdn,
                        "event_ts": iso_timestamp(moment) if rng.chance(0.7) else epoch_ms(moment),
                        "event_type": raw_type,
                        "quantity": quantity,
                        "unit": unit,
                    },
                )
            )
    drafts.sort(key=lambda d: (d[0], d[1]["event_id"]))
    clean = [row for _, row in drafts]
    n = len(clean)

    # Junk rows, each breaking exactly one rule.
    def junk(**changes) -> dict:
        row = dict(rng.choice(clean), event_id=rng.uuid())
        row["event_type"] = row["event_type"].upper()
        row.update(changes)
        return row

    missing_ts = [junk(event_ts=rng.choice(("", None))) for _ in range(problem_count(config.bad_value_rate, n))]
    future_ts = [
        junk(event_ts=iso_timestamp(midnight(date(2030, 1, 1)) + timedelta(seconds=rng.randint(0, 10**7))))
        for _ in range(problem_count(config.bad_value_rate, n))
    ]
    negative = [junk(quantity=-rng.randint(1, 500)) for _ in range(problem_count(config.bad_value_rate, n))]

    # Real events with a type the business does not recognise: kept, but flagged by a warning.
    unknown_idx = rng.pick(n, problem_count(config.unknown_event_type_rate, n))
    for i in unknown_idx:
        clean[i].update(event_type="MMS", quantity=1, unit="count")

    rows = scatter(rng, clean, missing_ts + future_ts + negative)
    truth = {
        "clean_event_count": n,
        "unknown_event_type_rows": len(unknown_idx),
        "missing_timestamp_rows": len(missing_ts),
        "future_timestamp_rows": len(future_ts),
        "negative_quantity_rows": len(negative),
    }
    return rows, truth


# ------------------------------------------------------------------------------- dataset -------


def generate(config: GeneratorConfig | None = None) -> Dataset:
    """Build every feed and the truth file for one config."""
    config = config or GeneratorConfig()
    people = build_people(config)
    services = build_services(config, people)
    at_risk = choose_at_risk(config, services)

    crm, crm_truth = build_crm(config, people)
    accounts = build_accounts(config, services)
    drifted = add_billing_email(config, services, people, accounts) if config.schema_drift else 0
    invoices, invoice_truth = build_invoices(config, services, at_risk)
    usage, usage_truth = build_usage(config, services, at_risk)
    notes, notes_truth = build_notes(config, people, at_risk, Rng(config.seed, "notes"), sys.modules[__name__])

    feeds = {
        "crm_customers": crm,
        "billing_accounts": accounts,
        "billing_invoices": invoices,
        "usage_events": usage,
    }
    # Kept out of `expected`: the notes exist on Databricks only, and Snowflake and BigQuery check that block too.
    counted = dict(feeds)
    feeds["call_notes"] = notes
    duplicates = len(crm_truth["rekeyed_duplicates"]) + len(crm_truth["redelivered_cust_ids"])
    truth = {
        "generator_version": __version__,
        "config": config.to_dict(),
        "customers": crm_truth,
        "services": {
            "service_count": len(services),
            "mobile_service_count": sum(s.is_mobile for s in services),
            "at_risk_customer_keys": sorted(at_risk),
        },
        "invoices": invoice_truth,
        "usage": usage_truth,
        "call_notes": notes_truth,
        "expected": {
            "bronze_rows": {f"{name}_raw": len(rows) for name, rows in counted.items()},
            "silver_rows": {
                "customer_conformed": len(crm),
                "customer": config.n_customers,
                "service": len(services),
                "invoice_conformed": len(invoices),
                "invoice": invoice_truth["clean_invoice_count"],
                "usage_event_conformed": len(usage),
                "usage_event": usage_truth["clean_event_count"],
            },
            "gold_rows": {"customer_360": config.n_customers},
            "quarantine_rows_by_rule": {
                "customer:duplicate": duplicates,
                "customer:customer_key_not_null": crm_truth["missing_id_rows"],
                "customer:signup_not_in_future": len(crm_truth["future_signup_cust_ids"]),
                "invoice:invoice_id_not_null": invoice_truth["missing_id_rows"],
                "invoice:amount_non_negative": len(invoice_truth["negative_amount_invoice_ids"]),
                "invoice:invoice_has_known_customer": len(invoice_truth["orphan_invoice_ids"]),
                "usage_event:event_ts_not_null": usage_truth["missing_timestamp_rows"],
                "usage_event:event_ts_not_in_future": usage_truth["future_timestamp_rows"],
                "usage_event:quantity_non_negative": usage_truth["negative_quantity_rows"],
            },
            "warning_failures": {
                "valid_email": len(crm_truth["invalid_email_customer_keys"]),
                "currency_accepted": len(invoice_truth["non_aud_invoice_ids"]),
                "event_type_accepted": usage_truth["unknown_event_type_rows"],
            },
        },
    }
    if drifted:
        truth["schema_drift"] = {"feed": "billing_accounts", "column": "billing_email", "rows": drifted}
    return Dataset(config=config, feeds=feeds, truth=truth)
