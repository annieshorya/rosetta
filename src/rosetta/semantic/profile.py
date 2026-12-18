"""Column profiles that describe values by their shape, never by the values themselves.

A shape replaces every upper-case letter with A, lower-case letter with a, digit with 9 and any
other character with ?, keeping common punctuation: `Priya.Nair@Example.com` becomes
`Aaaaa.Aaaa@Aaaaaaa.aaa`. Collapsing repeats gives `Aa.Aa@Aa.a`, which groups values of
different lengths. This is all the LLM sees (spec NFR-03).

The Databricks profiler (src/notebooks/profile_columns.py) computes the same thing in Spark with
the regular expressions below; `profile_values` is the plain-Python mirror the tests use.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable

ALLOWED_PUNCTUATION = " .,:;/@+#&()'_-"
SHAPE_ALPHABET = set("aA9?") | set(ALLOWED_PUNCTUATION)
MAX_SHAPE_LENGTH = 40
TOP_PATTERNS = 5
MASKED_SAMPLES = 3
TYPE_THRESHOLD = 0.95

# Java regular expressions for Spark (also valid in Python where noted).
SPARK_UPPER = r"\p{Lu}"
SPARK_LOWER = r"\p{Ll}"
SPARK_DIGIT = r"\p{Nd}"
SPARK_OTHER = r"[^aA9 .,:;/@+#&()'_\-]"
COLLAPSE = r"([aA9?])\1+"  # same in Python and Java; replacement is $1 in Spark, \1 in Python

# Checked on trimmed, non-empty values. Python and Java agree on all of these.
TYPE_PATTERNS = (
    ("boolean", r"(?i)^(true|false|y|n|yes|no)$"),
    ("integer", r"^-?[0-9]+$"),
    ("decimal", r"^-?[0-9]+\.[0-9]+$"),
    ("date", r"^([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}/[0-9]{2}/[0-9]{4})$"),
    ("timestamp", r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T.*|[0-9]{13})$"),
)
MIXED_DATE_TIME = "date or timestamp (mixed formats)"


def shape(value: str) -> str:
    """Letters, digits and unusual characters masked; common punctuation kept."""
    out = []
    for ch in value[:MAX_SHAPE_LENGTH]:
        category = unicodedata.category(ch)
        if category == "Lu":
            out.append("A")
        elif category == "Ll":
            out.append("a")
        elif category == "Nd":
            out.append("9")
        elif ch in ALLOWED_PUNCTUATION:
            out.append(ch)
        else:
            out.append("?")
    return "".join(out)


def collapse(masked: str) -> str:
    """Collapse runs of the same mask character: Aaaaa.Aaaa becomes Aa.Aa."""
    return re.sub(COLLAPSE, r"\1", masked)


def is_empty(value: str | None) -> bool:
    return value is None or value.strip() == ""


def infer_type(shares: dict[str, float]) -> str:
    """Pick the first type that at least 95% of non-empty values match."""
    for name, _ in TYPE_PATTERNS:
        if shares.get(name, 0.0) >= TYPE_THRESHOLD:
            return name
    if shares.get("date_or_timestamp", 0.0) >= TYPE_THRESHOLD:
        return MIXED_DATE_TIME
    return "string"


def type_shares(values: list[str]) -> dict[str, float]:
    if not values:
        return {}
    trimmed = [v.strip() for v in values]
    shares = {name: sum(bool(re.match(p, v)) for v in trimmed) / len(trimmed) for name, p in TYPE_PATTERNS}
    date, stamp = dict(TYPE_PATTERNS)["date"], dict(TYPE_PATTERNS)["timestamp"]
    shares["date_or_timestamp"] = sum(bool(re.match(date, v) or re.match(stamp, v)) for v in trimmed) / len(
        trimmed
    )
    return shares


def _ranked(counter: Counter, limit: int) -> list[tuple[str, int]]:
    """Most common first; ties broken alphabetically so results never depend on input order."""
    return sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:limit]


def profile_values(values: Iterable[str | None]) -> dict:
    """Profile one column. Returns only counts, lengths and shapes."""
    values = list(values)
    present = [v for v in values if not is_empty(v)]
    shapes = Counter(shape(v) for v in present)
    collapsed = Counter(collapse(shape(v)) for v in present)
    total, n = len(values), len(present)
    return {
        "row_count": total,
        "null_pct": round(100 * (total - n) / total, 1) if total else 0.0,
        "distinct_pct": round(100 * len(set(present)) / n, 1) if n else 0.0,
        "min_len": min((len(v) for v in present), default=0),
        "max_len": max((len(v) for v in present), default=0),
        "inferred_type": infer_type(type_shares(present)),
        "top_patterns": [{"pattern": p, "pct": round(100 * c / n, 1)} for p, c in _ranked(collapsed, TOP_PATTERNS)],
        "masked_samples": [p for p, _ in _ranked(shapes, MASKED_SAMPLES)],
    }


def only_shapes(profile: dict) -> bool:
    """True if every string the prompt will show is made of shape characters only."""
    strings = [p["pattern"] for p in profile.get("top_patterns", [])] + list(profile.get("masked_samples", []))
    return all(set(s) <= SHAPE_ALPHABET for s in strings)
