"""
Test suite for all normalizers (phone, date, location, skills).

Tests verify that normalizers:
1. Correctly normalize valid inputs to canonical format
2. Handle edge cases and malformed inputs gracefully
3. Return None/empty for unparseable inputs (never invent data)
"""

import pytest

from src.normalizers.phone import normalize_phone
from src.normalizers.date import normalize_date
from src.normalizers.location import normalize_location
from src.normalizers.skills import canonicalize_skill, normalize_skills



# ──────────────────────────────────────────────
# Phone Normalizer Tests
# ──────────────────────────────────────────────

class TestPhoneNormalizer:
    """E.164 phone normalization using Google's phonenumbers library."""

    def test_us_phone_with_country_code(self):
        result = normalize_phone('+1 415-555-0198')
        assert result == '+14155550198'

    def test_us_phone_parentheses_format(self):
        result = normalize_phone('(555) 123-4567', default_region='US')
        assert result is not None
        assert result.startswith('+1')

    def test_indian_phone(self):
        result = normalize_phone('+91-9876543210')
        assert result == '+919876543210'

    def test_indian_phone_without_country_code(self):
        result = normalize_phone('09876543210', default_region='IN')
        assert result is not None
        assert result.startswith('+91')

    def test_dots_format(self):
        result = normalize_phone('555.987.6543', default_region='US')
        assert result is not None
        assert result.startswith('+1')

    def test_empty_string_returns_none(self):
        result = normalize_phone('')
        assert result is None

    def test_garbage_returns_none(self):
        result = normalize_phone('not-a-phone-number')
        assert result is None

    def test_none_input_returns_none(self):
        # Edge case: Some sources may pass None
        result = normalize_phone(None)
        assert result is None


# ──────────────────────────────────────────────
# Date Normalizer Tests
# ──────────────────────────────────────────────

class TestDateNormalizer:
    """YYYY-MM date normalization."""

    def test_iso_format(self):
        result = normalize_date('2023-01')
        assert result == '2023-01'

    def test_month_name_year(self):
        result = normalize_date('January 2023')
        assert result == '2023-01'

    def test_abbreviated_month(self):
        result = normalize_date('Jan 2023')
        assert result == '2023-01'

    def test_year_only(self):
        result = normalize_date('2023')
        # Year-only should return YYYY-01 or just the year
        assert result is not None
        assert '2023' in result

    def test_present_returns_none(self):
        result = normalize_date('Present')
        assert result is None

    def test_current_returns_none(self):
        result = normalize_date('Current')
        assert result is None

    def test_none_returns_none(self):
        result = normalize_date(None)
        assert result is None

    def test_empty_returns_none(self):
        result = normalize_date('')
        assert result is None

    def test_full_date_extracts_year_month(self):
        result = normalize_date('2023-03-15')
        assert result == '2023-03'


# ──────────────────────────────────────────────
# Location Normalizer Tests
# ──────────────────────────────────────────────

class TestLocationNormalizer:
    """Location parsing with ISO-3166 country codes."""

    def test_city_country(self):
        result = normalize_location('Bangalore, India')
        assert result['country'] == 'IN'
        assert result['city'] is not None

    def test_us_city_state(self):
        result = normalize_location('San Francisco, CA')
        assert result['country'] == 'US'

    def test_full_us_location(self):
        result = normalize_location('New York, NY, USA')
        assert result['country'] == 'US'

    def test_country_only(self):
        result = normalize_location('India')
        assert result['country'] == 'IN'

    def test_empty_returns_none_fields(self):
        result = normalize_location('')
        assert result['city'] is None
        assert result['country'] is None

    def test_none_returns_none_fields(self):
        result = normalize_location(None)
        assert result['city'] is None
        assert result['country'] is None


# ──────────────────────────────────────────────
# Skills Normalizer Tests
# ──────────────────────────────────────────────

class TestSkillsNormalizer:
    """Skill canonicalization with synonym mapping."""

    def test_lowercase(self):
        assert canonicalize_skill('Python') == 'python'

    def test_reactjs_synonym(self):
        assert canonicalize_skill('ReactJS') == 'react'

    def test_react_dot_js_synonym(self):
        assert canonicalize_skill('React.js') == 'react'

    def test_nodejs_synonym(self):
        assert canonicalize_skill('Node.js') == 'nodejs'

    def test_kubernetes_synonym(self):
        assert canonicalize_skill('k8s') == 'kubernetes'

    def test_cpp_synonym(self):
        assert canonicalize_skill('C++') == 'cpp'

    def test_whitespace_stripping(self):
        assert canonicalize_skill('  Python  ') == 'python'

    def test_batch_canonicalize(self):
        skills = ['Python', 'python', 'PYTHON', 'JS', 'JavaScript']
        result = normalize_skills(skills)
        assert 'python' in result
        assert 'javascript' in result
        # Should deduplicate
        assert result.count('python') == 1

    def test_empty_skill(self):
        assert canonicalize_skill('') == ''

    def test_unknown_skill_preserved(self):
        """Skills not in synonym map should still be lowercased and kept."""
        assert canonicalize_skill('CustomFramework') == 'customframework'
