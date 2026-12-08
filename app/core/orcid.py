"""ORCID identifier normalization and ISO/IEC 7064 Mod 11-2 checksum validation."""

import re

_ORCID_URL_PREFIX_RE = re.compile(
    r"^https?://(?:www\.|sandbox\.)?orcid\.org/",
    re.IGNORECASE,
)
_ORCID_CANONICAL_RE = re.compile(r"^[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]$")
_ORCID_COMPACT_RE = re.compile(r"^[0-9]{15}[0-9X]$")


def compute_orcid_check_digit(base_digits: str) -> str:
    """Compute the ISO/IEC 7064 Mod 11-2 check digit for the first 15 ASCII digits of an ORCID."""
    if len(base_digits) != 15 or not (base_digits.isascii() and base_digits.isdigit()):
        raise ValueError("ORCID base must consist of exactly 15 ASCII digits.")

    total = 0
    for char in base_digits:
        total = (total + int(char)) * 2

    remainder = total % 11
    result = (12 - remainder) % 11
    return "X" if result == 10 else str(result)


def normalize_orcid(raw_value: str) -> str:
    """Normalize an ORCID string or URL into canonical 'XXXX-XXXX-XXXX-XXXX' format.

    Raises:
        ValueError: If the input does not match valid ORCID structure or fails checksum validation.
    """
    if not isinstance(raw_value, str):
        raise ValueError("ORCID must be a string.")

    cleaned = raw_value.strip()
    if not cleaned:
        raise ValueError("ORCID cannot be empty.")

    if _ORCID_URL_PREFIX_RE.match(cleaned):
        cleaned = _ORCID_URL_PREFIX_RE.sub("", cleaned, count=1).strip()
        if cleaned.endswith("/"):
            cleaned = cleaned[:-1]

    cleaned = cleaned.upper()

    if _ORCID_COMPACT_RE.match(cleaned):
        canonical = f"{cleaned[0:4]}-{cleaned[4:8]}-{cleaned[8:12]}-{cleaned[12:16]}"
    elif _ORCID_CANONICAL_RE.match(cleaned):
        canonical = cleaned
    else:
        raise ValueError(
            "Invalid ORCID format. Expected 'XXXX-XXXX-XXXX-XXXX' (with optional https://orcid.org/ prefix)."
        )

    digits_only = canonical.replace("-", "")
    expected_check_digit = compute_orcid_check_digit(digits_only[:15])
    if digits_only[15] != expected_check_digit:
        raise ValueError(
            f"Invalid ORCID checksum for '{canonical}': expected check digit '{expected_check_digit}', got '{digits_only[15]}'."
        )

    return canonical


def is_valid_orcid(raw_value: str | None) -> bool:
    """Return True if raw_value is a syntactically valid ORCID with a valid ISO 7064 checksum."""
    if not raw_value:
        return False
    try:
        normalize_orcid(raw_value)
    except ValueError:
        return False
    return True


def normalize_optional_orcid(raw_value: str | None) -> str | None:
    """Normalize an optional ORCID field, converting None or blank strings to None."""
    if raw_value is None:
        return None
    stripped = raw_value.strip()
    if not stripped:
        return None
    return normalize_orcid(stripped)