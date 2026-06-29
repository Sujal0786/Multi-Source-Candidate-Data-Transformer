"""
Date normalizer - flexible parsing to YYYY-MM canonical format.

Why YYYY-MM and not ISO 8601 (YYYY-MM-DD)?
    Candidate data rarely has day-level precision. Resumes say 'Jan 2023',
    ATS exports say '2023-01', recruiter notes say '2023'. Forcing DD=01
    would be fabricating data. YYYY-MM honestly represents what we know.

Why python-dateutil?
    The stdlib datetime.strptime requires exact format strings - you'd need
    a dozen patterns to cover real-world date formats. dateutil.parser handles
    'January 2023', 'Jan 2023', '01/2023', '2023-01', and dozens more with
    a single call. The fuzzy=True flag ignores surrounding text.

Sentinel values:
    'Present', 'Current', 'Now', 'Ongoing' -> None (means the role is active).
    This is a domain convention: None end_date = currently employed there.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from dateutil import parser as dateutil_parser

logger = logging.getLogger(__name__)

# Patterns that mean "this role is ongoing" - case-insensitive
_ONGOING_PATTERNS: set[str] = {"present", "current", "now", "ongoing", "today", ""}

# Year-only regex: exactly 4 digits, nothing else meaningful
_YEAR_ONLY_RE = re.compile(r"^\s*(\d{4})\s*$")

# Month/Year patterns like '01/2023' or '1-2023'
_MONTH_YEAR_RE = re.compile(r"^\s*(\d{1,2})\s*[/\-]\s*(\d{4})\s*$")


def normalize_date(raw_date: str | None) -> str | None:
    """Normalize a date string to YYYY-MM format.

    Args:
        raw_date: The raw date string. Can be any of:
            - '2023-01' (already canonical)
            - 'Jan 2023' or 'January 2023'
            - '01/2023'
            - '2023' (year only -> '2023-01')
            - 'Present', 'Current' (ongoing -> None)
            - None or '' (no data -> None)

    Returns:
        String in 'YYYY-MM' format, or None if the date represents an
        ongoing period or is unparseable.

    Examples:
        >>> normalize_date('Jan 2023')
        '2023-01'
        >>> normalize_date('2023')
        '2023-01'
        >>> normalize_date('Present')
        None
        >>> normalize_date(None)
        None
    """
    if raw_date is None:
        return None

    if not isinstance(raw_date, str):
        # Handle numeric years passed as int/float
        try:
            year = int(raw_date)
            if 1950 <= year <= 2100:
                return f"{year:04d}-01"
        except (ValueError, TypeError):
            pass
        logger.debug("Cannot normalize non-string date: %r", raw_date)
        return None

    cleaned = raw_date.strip()

    # Check for ongoing/present sentinel values
    if cleaned.lower() in _ONGOING_PATTERNS:
        return None

    # Already in YYYY-MM format? Validate and return
    if re.match(r"^\d{4}-\d{2}$", cleaned):
        return cleaned

    # Year-only: '2023' -> '2023-01'
    year_match = _YEAR_ONLY_RE.match(cleaned)
    if year_match:
        year = int(year_match.group(1))
        if 1950 <= year <= 2100:
            return f"{year:04d}-01"
        logger.debug("Year %d out of plausible range (1950-2100)", year)
        return None

    # Month/Year like '01/2023' or '1-2023'
    my_match = _MONTH_YEAR_RE.match(cleaned)
    if my_match:
        month = int(my_match.group(1))
        year = int(my_match.group(2))
        if 1 <= month <= 12 and 1950 <= year <= 2100:
            return f"{year:04d}-{month:02d}"
        logger.debug("Invalid month/year: %d/%d", month, year)
        return None

    # Fall back to dateutil for everything else ('Jan 2023', 'January 2023', etc.)
    try:
        # dayfirst=False because US format is more common in ATS data
        # fuzzy=True handles surrounding text like "Started Jan 2023"
        parsed = dateutil_parser.parse(cleaned, dayfirst=False, fuzzy=True)
        return f"{parsed.year:04d}-{parsed.month:02d}"
    except (ValueError, OverflowError) as exc:
        logger.debug("dateutil failed to parse '%s': %s", raw_date, exc)
        return None


def normalize_date_range(
    start: str | None, end: str | None
) -> tuple[str | None, str | None]:
    """Normalize a start/end date pair.

    Convenience wrapper that normalizes both dates and validates ordering.
    If start > end (chronologically), we log a warning but keep both values
    - the source data might legitimately be wrong, and we don't want to
    silently discard it.

    Args:
        start: Raw start date string.
        end: Raw end date string.

    Returns:
        Tuple of (normalized_start, normalized_end).
    """
    norm_start = normalize_date(start)
    norm_end = normalize_date(end)

    # Sanity check: start should be before end
    if norm_start and norm_end and norm_start > norm_end:
        logger.warning(
            "Date range inverted: start='%s' > end='%s' (from raw: '%s' -> '%s'). "
            "Keeping both values - source data may be incorrect.",
            norm_start,
            norm_end,
            start,
            end,
        )

    return norm_start, norm_end
