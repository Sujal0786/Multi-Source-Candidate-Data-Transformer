"""
Phone number normalizer - E.164 format via Google's libphonenumber.

Why phonenumbers (libphonenumber)?
    It's the same library Google uses internally for Contacts, Maps, and
    Android dialer. It handles:
    - International prefixes ('+91', '011-')
    - National formatting quirks ('(415) 555-1234')
    - Extension parsing ('x1234')
    - Validity checking (correct digit count per country)

Design choice - return None instead of best-guess:
    Wrong-but-confident data is worse than honestly-empty. If we can't parse
    a phone number, downstream consumers (SMS gateways, CRMs) would fail
    silently on garbage. Returning None forces explicit handling.
"""

from __future__ import annotations

import logging
import re

import phonenumbers

logger = logging.getLogger(__name__)


def normalize_phone(raw_phone: str, default_region: str = "US") -> str | None:
    """Normalize a phone number to E.164 format.

    Args:
        raw_phone: The raw phone string from any source. Can include parens,
            dashes, dots, spaces, country prefixes, extensions.
        default_region: ISO 3166-1 alpha-2 region code used when the number
            lacks an international prefix. Defaults to 'US' because that's
            the most common case in ATS data.

    Returns:
        E.164 formatted string (e.g. '+14155551234') or None if unparseable.

    Examples:
        >>> normalize_phone('(415) 555-1234')
        '+14155551234'
        >>> normalize_phone('+91 98765 43210')
        '+919876543210'
        >>> normalize_phone('not-a-phone')
        None
    """
    if not raw_phone or not isinstance(raw_phone, str):
        return None

    # Strip common noise characters that aren't part of phone number syntax
    cleaned = raw_phone.strip()

    # Quick reject: if there aren't at least 7 digit characters, it's not a phone
    digit_count = sum(c.isdigit() for c in cleaned)
    if digit_count < 7:
        logger.debug("Rejecting '%s': only %d digits (minimum 7)", raw_phone, digit_count)
        return None

    try:
        parsed = phonenumbers.parse(cleaned, default_region)
    except phonenumbers.NumberParseException as exc:
        logger.debug("Failed to parse phone '%s': %s", raw_phone, exc)
        return None

    # is_valid_number checks digit count, prefix validity, etc.
    # is_possible_number is more lenient - we want strict validation
    if not phonenumbers.is_valid_number(parsed):
        # Fall back to is_possible_number for partial matches
        # (some valid numbers fail is_valid due to incomplete metadata)
        if not phonenumbers.is_possible_number(parsed):
            logger.debug("Phone '%s' is neither valid nor possible", raw_phone)
            return None
        logger.debug(
            "Phone '%s' is possible but not fully valid - accepting with caution",
            raw_phone,
        )

    formatted = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    logger.debug("Normalized '%s' -> '%s'", raw_phone, formatted)
    return formatted


def normalize_phones(raw_phones: list[str], default_region: str = "US") -> list[str]:
    """Normalize and deduplicate a list of phone numbers.

    Why deduplicate here? Because the same number often appears in multiple
    formats across sources: '(415) 555-1234' in the CSV and '+1-415-555-1234'
    in the ATS. After E.164 normalization they're identical.

    Args:
        raw_phones: List of raw phone strings.
        default_region: Default region for parsing.

    Returns:
        Deduplicated list of E.164 phone strings, preserving first-seen order.
    """
    seen: set[str] = set()
    result: list[str] = []

    for raw in raw_phones:
        normalized = normalize_phone(raw, default_region)
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)

    return result
