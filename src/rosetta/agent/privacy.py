"""Last line of defence: remove contact details from an answer.

The functions never return personal data, so this should never find anything. It covers what they
cannot: a detail the user typed that the model repeats, or one the model makes up.
"""

from __future__ import annotations

import re

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Australian mobiles: 0412 345 678, 0412345678, +61 412 345 678, 61412345678
MOBILE = re.compile(r"(?<![\w.])(?:\+?61[ -]?|0)4\d{2}[ -]?\d{3}[ -]?\d{3}(?!\d)")


def find_contact_details(text: str) -> list[str]:
    return EMAIL.findall(text) + MOBILE.findall(text)


def redact(text: str) -> str:
    return MOBILE.sub("[phone removed]", EMAIL.sub("[email removed]", text))
