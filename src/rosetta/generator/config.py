"""Sizes and problem rates for the synthetic AcmeTel sources."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date


@dataclass(frozen=True)
class GeneratorConfig:
    """Everything that shapes the generated data. Same config, same files."""

    seed: int = 42
    n_customers: int = 5_000
    usage_events_target: int = 300_000
    n_batches: int = 3

    # The data describes AcmeTel up to this date.
    as_of: date = date(2026, 11, 30)
    invoice_start: date = date(2026, 1, 1)
    usage_days: int = 90

    # Integration problems (see docs/data_README.md)
    rekeyed_duplicate_rate: float = 0.03  # same person entered again under a new CRM id
    redelivered_rate: float = 0.01  # same CRM record delivered twice
    invalid_email_rate: float = 0.01  # kept, but fails the valid_email warning
    mixed_date_format_rate: float = 0.30  # dd/MM/yyyy instead of ISO (or the reverse for invoices)
    code_variant_rate: float = 0.20  # "Consumer" instead of "CONS", "data" instead of "DATA"
    kb_unit_rate: float = 0.15  # data usage reported in KB instead of MB
    orphan_invoice_rate: float = 0.01  # invoice for an account that does not exist
    bad_value_rate: float = 0.005  # per rule: missing ids, negative amounts, future dates
    non_aud_currency_rate: float = 0.002  # kept, but fails the currency_accepted warning
    unknown_event_type_rate: float = 0.002  # kept, but fails the event_type_accepted warning
    at_risk_rate: float = 0.05  # customers whose usage drops and who pay late (Phase 3 agent)

    # Phase 6: notes typed after a call, for AI Search. Some repeat the customer's personal details.
    notes_per_customer: float = 0.4
    personal_note_rate: float = 0.35

    # Phase 5: billing starts sending a new field, billing_email, with the last batch. Off by default, and then
    # the files are exactly the ones earlier versions wrote.
    schema_drift: bool = False

    @classmethod
    def small(cls, seed: int = 42) -> GeneratorConfig:
        """A few hundred customers: fast enough for unit tests and quick pipeline runs."""
        return cls(seed=seed, n_customers=200, usage_events_target=6_000, n_batches=2)

    def to_dict(self) -> dict:
        data = asdict(self)
        if not self.schema_drift:
            del data["schema_drift"]
        for key, value in data.items():
            if isinstance(value, date):
                data[key] = value.isoformat()
        return data


def problem_count(rate: float, base: int) -> int:
    """How many rows get a problem: at least one whenever the rate is above zero."""
    if rate <= 0 or base <= 0:
        return 0
    return max(1, round(rate * base))
