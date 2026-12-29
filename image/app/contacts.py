"""Common contact format shared by all sources, plus phone number normalization."""

import re
from dataclasses import dataclass, field

# Order in which the numbers of a contact appear in the phonebook.
KINDS = ("mobile", "home", "work", "other")


class SourceError(RuntimeError):
    """A contact source could not be read. Messages must never contain secret values."""


@dataclass
class Contact:
    name: str
    numbers: dict = field(default_factory=dict)  # kind -> list of numbers
    emails: set = field(default_factory=set)

    def add_number(self, kind, number):
        values = self.numbers.setdefault(kind, [])
        if number and number not in values:
            values.append(number)

    def all_numbers(self):
        """Numbers without duplicates, ordered by KINDS."""
        return list(dict.fromkeys(n for kind in KINDS for n in self.numbers.get(kind, [])))


# How numbers are written into the phonebook. The base only shows a caller name if
# the number matches exactly what the provider signals.
NUMBER_FORMATS = ("national", "e164")


def format_number(number, number_format="national", country_code="+49"):
    """Format an E.164 number for the phonebook. Foreign numbers always keep the "+"."""
    if number_format == "national" and number.startswith(country_code):
        return f"0{number[len(country_code):]}"
    return number


def normalize_number(raw, country_code="+49"):
    """Return the E.164 form. Short codes and numbers without area code stay as they are."""
    text = raw.strip()
    if text.startswith(("+", "00")):
        text = text.replace("(0)", "")
    digits = re.sub(r"[^0-9*#]", "", text)
    if not digits:
        return ""
    if text.startswith("+"):
        return f"+{digits}"
    if digits.startswith("00"):
        return f"+{digits[2:]}"
    if digits.startswith("0"):
        return f"{country_code}{digits[1:]}"
    return digits
