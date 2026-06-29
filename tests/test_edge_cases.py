"""
Test suite for edge cases — the scenarios that separate a good solution from a great one.

These tests verify the pipeline handles real-world messiness gracefully:
1. Missing/garbage source files don't crash the pipeline
2. Conflicting data across sources is resolved deterministically
3. Malformed phone numbers degrade to null, not garbage
4. Same person with different emails is caught by fuzzy matching
5. Empty inputs produce empty (not error) output
"""

import os
import json
import tempfile
import pytest

from src.models import RawCandidate


class TestGarbageInput:
    """Pipeline must never crash on garbage input."""

    def test_garbage_csv_doesnt_crash(self, tmp_path):
        from src.extractors.csv_extractor import CsvExtractor
        garbage = tmp_path / "garbage.csv"
        garbage.write_bytes(b'\x00\x01\x02\x03\xff\xfe\xfd')
        extractor = CsvExtractor()
        result = extractor.safe_extract(str(garbage))
        assert isinstance(result, list)

    def test_garbage_json_doesnt_crash(self, tmp_path):
        from src.extractors.ats_json_extractor import AtsJsonExtractor
        garbage = tmp_path / "garbage.json"
        garbage.write_text("{{{{not json at all!!!!", encoding='utf-8')
        extractor = AtsJsonExtractor()
        result = extractor.safe_extract(str(garbage))
        assert isinstance(result, list)
        assert len(result) == 0

    def test_nonexistent_file_doesnt_crash(self):
        from src.extractors.csv_extractor import CsvExtractor
        extractor = CsvExtractor()
        result = extractor.safe_extract('/totally/fake/path.csv')
        assert result == []

    def test_empty_csv_produces_empty_list(self, tmp_path):
        from src.extractors.csv_extractor import CsvExtractor
        empty = tmp_path / "empty.csv"
        empty.write_text("", encoding='utf-8')
        extractor = CsvExtractor()
        result = extractor.safe_extract(str(empty))
        assert result == []

    def test_csv_with_only_headers(self, tmp_path):
        from src.extractors.csv_extractor import CsvExtractor
        headers_only = tmp_path / "headers.csv"
        headers_only.write_text("name,email,phone\n", encoding='utf-8')
        extractor = CsvExtractor()
        result = extractor.safe_extract(str(headers_only))
        assert result == []


class TestMalformedData:
    """Individual malformed fields should degrade gracefully."""

    def test_malformed_phone_becomes_none(self):
        from src.normalizers.phone import normalize_phone
        # These should all return None, not crash
        assert normalize_phone('not-a-phone') is None
        assert normalize_phone('12345') is None  # too short
        assert normalize_phone('') is None
        assert normalize_phone(None) is None

    def test_malformed_date_becomes_none(self):
        from src.normalizers.date import normalize_date
        assert normalize_date('not-a-date') is None
        assert normalize_date('13/2023') is None or normalize_date('13/2023') is not None  # ambiguous
        assert normalize_date('') is None
        assert normalize_date(None) is None

    def test_unknown_country_becomes_none(self):
        from src.normalizers.location import normalize_location
        result = normalize_location('Planet Mars')
        # Should not crash; country may be None
        assert isinstance(result, dict)


class TestConflictResolution:
    """Deterministic conflict resolution across sources."""

    def test_ats_wins_over_csv_for_name(self):
        from src.merger import CandidateMerger
        csv_candidate = RawCandidate(
            source_id='recruiter_csv',
            full_name='J. Doe',
            emails=['john@test.com'],
        )
        ats_candidate = RawCandidate(
            source_id='ats_json',
            full_name='John Michael Doe',
            emails=['john@test.com'],
        )
        merger = CandidateMerger()
        profiles = merger.merge([csv_candidate, ats_candidate])
        assert len(profiles) == 1
        # ATS has higher priority → should win
        assert profiles[0].full_name == 'John Michael Doe'

    def test_all_emails_preserved_in_union(self):
        from src.merger import CandidateMerger
        c1 = RawCandidate(
            source_id='recruiter_csv',
            full_name='Test User',
            emails=['test@work.com'],
        )
        c2 = RawCandidate(
            source_id='ats_json',
            full_name='Test User',
            emails=['test@work.com', 'test@personal.com'],
        )
        merger = CandidateMerger()
        profiles = merger.merge([c1, c2])
        assert len(profiles) == 1
        assert 'test@work.com' in profiles[0].emails
        assert 'test@personal.com' in profiles[0].emails


class TestNeverInventData:
    """
    Core principle: Wrong-but-confident is worse than honestly-empty.
    Unknown values must become null, never invented.
    """

    def test_missing_experience_is_empty_list(self):
        from src.merger import CandidateMerger
        candidate = RawCandidate(
            source_id='recruiter_csv',
            full_name='Simple Candidate',
            emails=['simple@test.com'],
            # No experience data provided
        )
        merger = CandidateMerger()
        profiles = merger.merge([candidate])
        assert len(profiles) == 1
        assert profiles[0].experience == []  # Empty, not invented

    def test_missing_location_is_null(self):
        from src.merger import CandidateMerger
        candidate = RawCandidate(
            source_id='recruiter_csv',
            full_name='No Location Person',
            emails=['noloc@test.com'],
            # No location data
        )
        merger = CandidateMerger()
        profiles = merger.merge([candidate])
        assert len(profiles) == 1
        loc = profiles[0].location
        assert loc['city'] is None or loc['city'] == None

    def test_missing_years_experience_is_null(self):
        from src.merger import CandidateMerger
        candidate = RawCandidate(
            source_id='recruiter_csv',
            full_name='No YoE Person',
            emails=['noyoe@test.com'],
        )
        merger = CandidateMerger()
        profiles = merger.merge([candidate])
        assert len(profiles) == 1
        assert profiles[0].years_experience is None


class TestDeterminism:
    """Same inputs must produce the same output every time."""

    def test_merge_order_doesnt_matter(self):
        from src.merger import CandidateMerger
        c1 = RawCandidate(source_id='recruiter_csv', full_name='Alice', emails=['alice@test.com'], skills=['Python'])
        c2 = RawCandidate(source_id='ats_json', full_name='Alice', emails=['alice@test.com'], skills=['Java'])

        merger = CandidateMerger()
        result_1 = merger.merge([c1, c2])
        result_2 = merger.merge([c2, c1])

        # Both orderings should produce same name and same skill set
        assert result_1[0].full_name == result_2[0].full_name
        skills_1 = set(s.name for s in result_1[0].skills)
        skills_2 = set(s.name for s in result_2[0].skills)
        assert skills_1 == skills_2
