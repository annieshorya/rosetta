"""Call notes: what a support agent typed after talking to a customer (Phase 6).

Free text is where personal data hides, so some notes repeat the customer's own name, email, phone number, date of
birth or address, as real ones do. The truth file counts them, and rosetta-verify checks that the redacted
copy in silver and gold holds none of them.
"""

from __future__ import annotations

from datetime import timedelta

TOPICS = {
    "price": (
        "Customer says a competitor offers more data for less and wants us to match it.",
        "Asked for a cheaper plan. Says the bill is too high for what they use.",
        "Unhappy about the price rise. Will compare other providers this weekend.",
        "Wants a loyalty discount or they will cancel at the end of the month.",
    ),
    "network": (
        "Calls keep dropping at home since the tower work. Says it has been weeks.",
        "Mobile data is very slow in the evening and pages do not load.",
        "No signal inside the house. Asked if a booster would help.",
        "Third contact about poor coverage. Customer is frustrated and wants to leave.",
    ),
    "billing": (
        "Charged twice this month and wants a refund.",
        "Did not understand the extra data charge. Explained how excess usage is billed.",
        "Asked for more time to pay the latest invoice. Payment extension given.",
        "Card on file expired, so the automatic payment failed. Sent the payment link.",
    ),
    "broadband": (
        "Broadband drops out several times a day. Modem restart did not fix it.",
        "Technician did not turn up for the booked visit. New appointment made.",
        "Internet speed is well below the plan speed. Line test ordered.",
        "Wants to work from home and asked which broadband plan has faster uploads.",
    ),
    "moving": (
        "Moving house next month and wants the service transferred.",
        "Asked how long it takes to connect broadband at a new place.",
    ),
    "roaming": (
        "Travelling overseas and asked how to turn on roaming.",
        "Surprised by roaming charges from a trip. Explained the daily pass.",
    ),
    "how_to": (
        "Needed help setting up voicemail on a new handset. Resolved on the call.",
        "Lost the SIM card. Old SIM blocked and a replacement sent.",
        "Asked how to check data use in the app. Walked through the steps.",
    ),
    "praise": (
        "Called to say thanks for the quick fix last week. Very happy with the service.",
        "Pleased with the new plan and the faster speed.",
    ),
}
USUAL = (
    ("price", 0.14), ("network", 0.14), ("billing", 0.20), ("broadband", 0.16),
    ("moving", 0.09), ("roaming", 0.08), ("how_to", 0.13), ("praise", 0.06),
)  # fmt: skip
AT_RISK = (("price", 0.45), ("network", 0.40), ("billing", 0.15))
FOLLOW_UPS = (
    "Will call back on Friday.", "No further action.", "Passed to the second-line team.",
    "Customer asked for an update by text.", "Case left open.", "",
)  # fmt: skip
CHANNELS = (("phone", 0.6), ("chat", 0.2), ("store", 0.12), ("email", 0.08))
PERSONAL_KINDS = ("name", "email", "phone", "dob", "address")


def build_notes(config, people: list, at_risk: set[int], rng, fmt) -> tuple[list[dict], dict]:
    """fmt is the build module: its helpers write values the messy way the other feeds do."""
    total = round(config.notes_per_customer * config.n_customers)
    by_key = {p.key: p for p in people}
    # Customers who are about to leave have usually called: one to three times each.
    keys = [key for key in sorted(at_risk) for _ in range(rng.randint(1, 3))][:total]
    keys += [people[rng.randint(0, len(people) - 1)].key for _ in range(total - len(keys))]

    drafts = []
    for i, key in enumerate(keys):
        person = by_key[key]
        first_day = max(person.signup_date, config.as_of - timedelta(days=config.usage_days))
        day = rng.date_between(first_day, config.as_of)
        moment = fmt.midnight(day) + timedelta(seconds=rng.randint(8 * 3600, 18 * 3600))
        topic = rng.weighted(AT_RISK if key in at_risk else USUAL)
        parts = [rng.choice(TOPICS[topic])]
        kinds = []
        if rng.chance(config.personal_note_rate):
            kinds = [PERSONAL_KINDS[k] for k in rng.pick(len(PERSONAL_KINDS), rng.randint(1, 2))]
        for kind in kinds:
            parts.append(
                {
                    "name": f"Spoke to {person.first_name} {person.last_name}."
                    if rng.chance(0.5) else f"{person.first_name.upper()} was polite.",
                    "email": f"Send the reply to {fmt.messy_email(person.email, rng).strip()} please.",
                    "phone": f"Best number is {fmt.messy_mobile(person.mobile, rng)}.",
                    "dob": f"Verified with date of birth {fmt.au_date(person.date_of_birth)}.",
                    "address": f"Service address {person.address_line}.",
                }[kind]
            )
        parts.append(rng.choice(FOLLOW_UPS))
        drafts.append((moment, i, key, " ".join(p for p in parts if p), kinds))

    drafts.sort(key=lambda d: (d[0], d[1]))
    rows = [
        {
            "note_no": f"NOTE-{number:06d}",
            "cust_ref": f"CUST-{key:06d}" if rng.chance(0.7) else f"C{key}",
            "logged_at": fmt.iso_timestamp(moment) if rng.chance(0.7) else fmt.epoch_ms(moment),
            "channel": rng.weighted(CHANNELS),
            "note": note,
        }
        for number, (moment, _, key, note, _) in enumerate(drafts, start=1)
    ]
    truth = {
        "rows": len(rows),
        "rows_with_personal_data": sum(bool(d[4]) for d in drafts),
        "personal_data_by_kind": {kind: sum(kind in d[4] for d in drafts) for kind in PERSONAL_KINDS},
    }
    return rows, truth
