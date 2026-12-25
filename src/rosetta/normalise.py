"""Python mirror of the silver normalisation rules in src/pipelines/silver_conformed.sql.

The pipeline runs the SQL; these functions exist so unit tests can check, without Spark, that the
generator's output is parseable by the same rules and that the truth file's expected counts hold.
Keep the two in step when either changes.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

CUSTOMER_KEY = re.compile(r"([0-9]+)$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AU_DATE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
ISO_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

SEGMENTS = {"cons": "consumer", "consumer": "consumer", "smb": "small_business", "small business": "small_business"}
STATUSES = {"a": "active", "active": "active", "1": "active", "i": "inactive", "inactive": "inactive", "0": "inactive"}
ACCOUNT_STATUSES = {"OPEN": "active", "SUSP": "suspended", "CLOSED": "closed"}
PAID_FLAGS = {"y": True, "true": True, "n": False, "false": False}


def text(value: object) -> str | None:
    """How a value looks in bronze: a string, or None. JSON booleans arrive as 'true'/'false'."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def trim(value: object) -> str | None:
    """SQL trim(): strips spaces only."""
    raw = text(value)
    return None if raw is None else raw.strip(" ")


def customer_key(value: object) -> int | None:
    """CUST-000123, C123 and c-000123 all become 123."""
    raw = trim(value)
    match = CUSTOMER_KEY.search(raw) if raw else None
    return int(match.group(1)) if match else None


def email(value: object) -> str | None:
    raw = trim(value)
    return None if raw is None else raw.lower()


def is_valid_email(value: str | None) -> bool:
    return value is not None and EMAIL.match(value) is not None


def e164_au(value: object) -> str | None:
    """Australian mobile to E.164: '0412 345 678' and '+61 412 345 678' become '+61412345678'."""
    raw = text(value)
    if raw is None:
        return None
    digits = re.sub(r"[^0-9]", "", raw)
    if re.fullmatch(r"614[0-9]{8}", digits):
        return "+" + digits
    if re.fullmatch(r"04[0-9]{8}", digits):
        return "+61" + digits[1:]
    return None


def parse_date(value: object) -> date | None:
    """yyyy-MM-dd or dd/MM/yyyy."""
    raw = trim(value)
    if raw and ISO_DATE.match(raw):
        return date.fromisoformat(raw)
    if raw and AU_DATE.match(raw):
        return datetime.strptime(raw, "%d/%m/%Y").date()
    return None


def parse_epoch_or_date(value: object) -> datetime | None:
    """Epoch milliseconds, dd/MM/yyyy or yyyy-MM-dd (billing 'opened')."""
    raw = trim(value)
    if raw and raw.lstrip("-").isdigit():
        return EPOCH + timedelta(milliseconds=int(raw))
    parsed = parse_date(raw)
    return None if parsed is None else datetime(parsed.year, parsed.month, parsed.day, tzinfo=timezone.utc)


def parse_timestamp(value: object) -> datetime | None:
    """Epoch milliseconds or ISO 8601 with a Z suffix (usage 'event_ts')."""
    raw = trim(value)
    if not raw:
        return None
    if raw.lstrip("-").isdigit():
        return EPOCH + timedelta(milliseconds=int(raw))
    if ISO_TIMESTAMP.match(raw):
        return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return None


def segment(value: object) -> str | None:
    raw = trim(value)
    return None if raw is None else SEGMENTS.get(raw.lower())


def status(value: object) -> str | None:
    raw = trim(value)
    return None if raw is None else STATUSES.get(raw.lower())


def account_status(value: object) -> str | None:
    raw = trim(value)
    return None if raw is None else ACCOUNT_STATUSES.get(raw.upper())


def is_paid(value: object) -> bool | None:
    raw = trim(value)
    return None if raw is None else PAID_FLAGS.get(raw.lower())


def event_type(value: object) -> str | None:
    raw = trim(value)
    return None if raw is None else raw.upper()


def quantity_in_standard_unit(quantity: object, unit: object) -> float | None:
    """Data in MB (KB divided by 1024); voice seconds and SMS counts unchanged."""
    raw = trim(quantity)
    try:
        number = float(raw) if raw else None
    except ValueError:
        return None
    if number is None:
        return None
    return number / 1024 if (trim(unit) or "").lower() == "kb" else number


# Call notes (Phase 6). The same patterns are in src/pipelines/call_notes.sql; a test compares them.
NOTE_EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*"
NOTE_MOBILE = r"(?<![\w.])(?:\+?61[ -]?|0)4\d{2}[ -]?\d{3}[ -]?\d{3}(?!\d)"
NOTE_DATE = r"\b\d{1,2}/\d{1,2}/\d{4}\b"


def redact_note(note: str, first_name: str | None, last_name: str | None, address_line: str | None) -> str | None:
    """The note without the customer's own details. None if the customer is unknown: then nothing is shown."""
    if not (first_name and last_name and address_line):
        return None
    first, last = re.escape(first_name), re.escape(last_name)
    note = re.sub(NOTE_EMAIL, "[email]", note)
    note = re.sub(NOTE_MOBILE, "[phone]", note)
    note = re.sub(NOTE_DATE, "[date]", note)
    note = re.sub(rf"\b{re.escape(address_line)}\b", "[address]", note, flags=re.IGNORECASE)
    return re.sub(rf"\b(?:{first}\s+{last}|{first}|{last})\b", "[name]", note, flags=re.IGNORECASE)
