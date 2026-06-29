"""
Location normalizer - parse free-text locations into {city, region, country}.

Why pycountry?
    It bundles ISO 3166 (countries) and ISO 3166-2 (subdivisions) databases,
    so we get authoritative country codes without maintaining our own list.
    The fuzzy_search function handles misspellings and partial matches.

Why a US state lookup table?
    Resumes overwhelmingly use 'CA' or 'California' without 'US'. Since
    US candidates dominate English-language ATS data, a fast lookup for
    the 50 states + DC + territories avoids slow fuzzy searches for the
    most common case.

Parsing strategy:
    We split on commas and work right-to-left because the rightmost token
    is almost always the country (or state-implying-country). This handles:
    - 'San Francisco, CA'          -> {city: SF, region: California, country: US}
    - 'Bangalore, India'           -> {city: Bangalore, country: IN}
    - 'New York, NY, USA'          -> {city: NY, region: NY, country: US}
    - 'India'                      -> {country: IN}
"""

from __future__ import annotations

import logging
from typing import Any

import pycountry

logger = logging.getLogger(__name__)


# --- US state abbreviation -> full name mapping ---
# Why hand-code instead of using pycountry subdivisions?
# Because pycountry.subdivisions lookup is O(n) over ~5000 entries,
# and this table covers the 90% case in under a microsecond.
US_STATE_ABBREVS: dict[str, str] = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
    "PR": "Puerto Rico", "GU": "Guam", "VI": "Virgin Islands",
}

# Reverse mapping: full state name -> abbreviation (for normalization)
_STATE_NAME_TO_ABBREV: dict[str, str] = {
    v.lower(): k for k, v in US_STATE_ABBREVS.items()
}

# Common country name aliases -> ISO 3166-1 alpha-2
# Why maintain this? pycountry.countries.lookup() handles official names,
# but fails on colloquial abbreviations people actually use on resumes.
COUNTRY_ALIASES: dict[str, str] = {
    "us": "US", "usa": "US", "u.s.": "US", "u.s.a.": "US",
    "united states": "US", "united states of america": "US", "america": "US",
    "uk": "GB", "u.k.": "GB", "united kingdom": "GB", "england": "GB",
    "great britain": "GB", "britain": "GB",
    "india": "IN", "bharat": "IN",
    "canada": "CA",
    "australia": "AU", "aus": "AU",
    "germany": "DE", "deutschland": "DE",
    "france": "FR",
    "japan": "JP",
    "china": "CN", "prc": "CN",
    "brazil": "BR", "brasil": "BR",
    "singapore": "SG",
    "israel": "IL",
    "ireland": "IE",
    "netherlands": "NL", "holland": "NL",
    "sweden": "SE",
    "switzerland": "CH",
    "south korea": "KR", "korea": "KR",
    "spain": "ES",
    "italy": "IT",
    "mexico": "MX",
    "uae": "AE", "united arab emirates": "AE",
    "new zealand": "NZ",
    "poland": "PL",
    "portugal": "PT",
    "russia": "RU",
    "taiwan": "TW",
    "turkey": "TR",
    "vietnam": "VN",
    "argentina": "AR",
    "colombia": "CO",
    "philippines": "PH",
    "indonesia": "ID",
    "malaysia": "MY",
    "thailand": "TH",
    "nigeria": "NG",
    "south africa": "ZA",
    "egypt": "EG",
    "pakistan": "PK",
    "bangladesh": "BD",
    "kenya": "KE",
    "remote": None,  # Special case: 'Remote' is not a location
}


def _resolve_country(token: str) -> str | None:
    """Try to resolve a string to an ISO 3166-1 alpha-2 country code.

    Strategy (ordered by speed):
    1. Check our alias table (instant, covers common cases)
    2. Check if it's already a valid 2-letter code
    3. Use pycountry exact lookup
    4. Use pycountry fuzzy search (slowest, last resort)

    Returns None if no match found - we don't guess.
    """
    lowered = token.lower().strip().rstrip(".")

    # 1. Alias table (fastest path - covers ~95% of real-world data)
    if lowered in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[lowered]

    # 2. Already an ISO alpha-2 code? (e.g., 'US', 'IN', 'GB')
    uppered = token.strip().upper()
    if len(uppered) == 2:
        try:
            country = pycountry.countries.get(alpha_2=uppered)
            if country:
                return country.alpha_2
        except (KeyError, LookupError):
            pass

    # 3. Exact pycountry lookup (handles official names)
    try:
        country = pycountry.countries.lookup(token.strip())
        return country.alpha_2
    except LookupError:
        pass

    # 4. Fuzzy search (handles typos, partial names)
    try:
        results = pycountry.countries.search_fuzzy(token.strip())
        if results:
            return results[0].alpha_2
    except LookupError:
        pass

    return None


def _resolve_us_state(token: str) -> tuple[str, str] | None:
    """Check if a token is a US state abbreviation or name.

    Returns (abbreviation, full_name) or None.
    """
    stripped = token.strip().upper()

    # Check abbreviation
    if stripped in US_STATE_ABBREVS:
        return (stripped, US_STATE_ABBREVS[stripped])

    # Check full name
    lowered = token.strip().lower()
    if lowered in _STATE_NAME_TO_ABBREV:
        abbrev = _STATE_NAME_TO_ABBREV[lowered]
        return (abbrev, US_STATE_ABBREVS[abbrev])

    return None


def normalize_location(raw_location: str | None) -> dict[str, str | None]:
    """Parse a free-text location into structured {city, region, country}.

    The parser works right-to-left on comma-separated tokens:
    - Rightmost token is checked for country first, then US state
    - If a US state is found, country is inferred as 'US'
    - Remaining tokens fill city (leftmost) and region (middle)

    Args:
        raw_location: Free-text location string. Examples:
            'San Francisco, CA'
            'Bangalore, India'
            'New York, NY, USA'
            'Remote'
            None

    Returns:
        Dict with keys: city, region, country (all nullable).
        Country is ISO 3166-1 alpha-2 when resolved, None otherwise.

    Examples:
        >>> normalize_location('San Francisco, CA')
        {'city': 'San Francisco', 'region': 'California', 'country': 'US'}
        >>> normalize_location('India')
        {'city': None, 'region': None, 'country': 'IN'}
    """
    result: dict[str, str | None] = {"city": None, "region": None, "country": None}

    if not raw_location or not isinstance(raw_location, str):
        return result

    cleaned = raw_location.strip()
    if not cleaned:
        return result

    # Handle 'Remote' as a special non-location
    if cleaned.lower() in ("remote", "remote work", "anywhere"):
        return result

    # Split on commas and strip each token
    tokens = [t.strip() for t in cleaned.split(",") if t.strip()]

    if not tokens:
        return result

    # --- Strategy: work right-to-left ---

    # Try rightmost token as country
    # If the rightmost token is a US state abbreviation and we have other tokens (e.g., "City, ST"),
    # treat it as a state (meaning country is US) rather than resolving it as a country (e.g. CA -> Canada).
    is_state_abbrev = len(tokens[-1].upper()) == 2 and tokens[-1].upper() in US_STATE_ABBREVS
    if len(tokens) > 1 and is_state_abbrev:
        country_code = None
    else:
        country_code = _resolve_country(tokens[-1])

    if country_code:
        tokens = tokens[:-1]  # consume the country token
        result["country"] = country_code

        # If we still have tokens, check if the new rightmost is a US state
        if country_code == "US" and tokens:
            state_info = _resolve_us_state(tokens[-1])
            if state_info:
                result["region"] = state_info[1]  # full name
                tokens = tokens[:-1]
    else:
        # Rightmost wasn't a country - check if it's a US state
        state_info = _resolve_us_state(tokens[-1])
        if state_info:
            result["region"] = state_info[1]
            result["country"] = "US"  # US state implies US country
            tokens = tokens[:-1]
        else:
            # Single token that's not a country or state - treat as city
            # (e.g., 'Bangalore' without country)
            pass

    # Remaining tokens: leftmost = city, middle = region (if not set)
    if tokens:
        result["city"] = tokens[0]
        if len(tokens) > 1 and result["region"] is None:
            # Middle token might be a state/region
            state_info = _resolve_us_state(tokens[-1])
            if state_info:
                result["region"] = state_info[1]
                result["country"] = result["country"] or "US"
            else:
                result["region"] = tokens[-1]

    logger.debug("Normalized location '%s' -> %s", raw_location, result)
    return result


def normalize_location_fields(
    city: str | None = None,
    region: str | None = None,
    country: str | None = None,
) -> dict[str, str | None]:
    """Normalize pre-split location fields.

    For sources that already provide city/region/country separately
    (like some ATS exports), we just need to resolve the country code
    and expand state abbreviations.

    Args:
        city: City name.
        region: State/province/region.
        country: Country name or code.

    Returns:
        Normalized {city, region, country} dict.
    """
    result: dict[str, str | None] = {"city": city, "region": None, "country": None}

    # Resolve country
    if country:
        result["country"] = _resolve_country(country) or country

    # Resolve region (US state expansion)
    if region:
        state_info = _resolve_us_state(region)
        if state_info:
            result["region"] = state_info[1]
            result["country"] = result["country"] or "US"
        else:
            result["region"] = region

    return result
