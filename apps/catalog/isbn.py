"""ISBN-10 / ISBN-13 normalisation, validation and conversion.

Pure functions with no Django imports, so they are trivially testable and
reusable from forms, services and the CSV import pipeline.

Normalised form: digits only, uppercase, no hyphens or spaces. An ISBN-10
check digit may be ``X`` (Roman numeral ten).
"""

from __future__ import annotations

import re

_HYPHENS_RE = re.compile(r"[\s\-\u2010-\u2015]")
_ISBN10_RE = re.compile(r"^\d{9}[\dX]$")
_ISBN13_RE = re.compile(r"^\d{13}$")
_YEAR_RE = re.compile(r"\d{4}")

ISBN10_LENGTH = 10
ISBN13_LENGTH = 13


class ISBNError(ValueError):
    """Raised when a supplied ISBN fails normalisation or checksum validation."""


def normalize(value: str | None) -> str:
    """Strip hyphens/whitespace and uppercase. Returns ``''`` for falsy input."""
    if not value:
        return ""
    return _HYPHENS_RE.sub("", str(value)).upper()


def _isbn10_check_digit(body: str) -> str:
    """Compute the ISBN-10 check digit for a 9-character numeric body."""
    total = sum((10 - i) * int(digit) for i, digit in enumerate(body))
    check = (11 - total % 11) % 11
    return "X" if check == 10 else str(check)


def _isbn13_check_digit(body: str) -> str:
    """Compute the ISBN-13 check digit for a 12-character numeric body."""
    total = sum((1 if i % 2 == 0 else 3) * int(digit) for i, digit in enumerate(body))
    return str((10 - total % 10) % 10)


def is_valid_isbn10(value: str) -> bool:
    value = normalize(value)
    if not _ISBN10_RE.match(value):
        return False
    digits = [int(d) for d in value[:9]] + [10 if value[9] == "X" else int(value[9])]
    return sum((10 - i) * d for i, d in enumerate(digits)) % 11 == 0


def is_valid_isbn13(value: str) -> bool:
    value = normalize(value)
    if not _ISBN13_RE.match(value):
        return False
    digits = [int(d) for d in value]
    return sum((1 if i % 2 == 0 else 3) * d for i, d in enumerate(digits)) % 10 == 0


def isbn10_to_isbn13(isbn10: str) -> str:
    """Convert a valid ISBN-10 to its equivalent 978-prefixed ISBN-13."""
    isbn10 = normalize(isbn10)
    if not is_valid_isbn10(isbn10):
        raise ISBNError("Cannot convert an invalid ISBN-10.")
    body = "978" + isbn10[:9]
    return body + _isbn13_check_digit(body)


def isbn13_to_isbn10(isbn13: str) -> str | None:
    """Convert a valid 978-prefixed ISBN-13 back to ISBN-10.

    Only ``978``-prefixed ISBN-13s have ISBN-10 equivalents (per the ISBN
    standard); ``None`` is returned for anything else.
    """
    isbn13 = normalize(isbn13)
    if not is_valid_isbn13(isbn13):
        raise ISBNError("Cannot convert an invalid ISBN-13.")
    if not isbn13.startswith("978"):
        return None
    body = isbn13[3:12]
    return body + _isbn10_check_digit(body)


def parse(value: str | None) -> dict[str, str | None]:
    """Normalise and validate a user-supplied ISBN in either format.

    Returns ``{"isbn10": ..., "isbn13": ...}`` where the counterpart format is
    derived when possible (missing key or ``None`` when not derivable).

    Raises :class:`ISBNError` with a user-safe message when invalid.
    """
    cleaned = normalize(value)
    if not cleaned:
        raise ISBNError("ISBN is empty.")

    if len(cleaned) == ISBN10_LENGTH:
        if not is_valid_isbn10(cleaned):
            raise ISBNError("ISBN-10 checksum validation failed; please check the digits.")
        return {"isbn10": cleaned, "isbn13": isbn10_to_isbn13(cleaned)}

    if len(cleaned) == ISBN13_LENGTH:
        if not is_valid_isbn13(cleaned):
            raise ISBNError("ISBN-13 checksum validation failed; please check the digits.")
        return {"isbn10": isbn13_to_isbn10(cleaned), "isbn13": cleaned}

    raise ISBNError(
        f"ISBN must be 10 or 13 characters after removing hyphens (got {len(cleaned)})."
    )


def extract_year(text: str | None) -> int | None:
    """Pull the first plausible 4-digit year out of free-form metadata text."""
    if not text:
        return None
    match = _YEAR_RE.search(str(text))
    if not match:
        return None
    year = int(match.group(0))
    if year < 1400 or year > 2100:
        return None
    return year
