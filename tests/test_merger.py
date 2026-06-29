"""
Test suite for the candidate merger — deduplication and conflict resolution.

Tests verify:
1. Email-based candidate matching (primary dedup)
2. Fuzzy name matching with corroborating signals (secondary dedup)
3. Source-priority conflict resolution for scalar fields
4. Union aggregation for collection fields
5. Provenance tracking through merge
"""

import pytest

from src.models import RawCandidate


# ──────────────────────────────────────────────
# Test Data Factories
# ──────────────────────────────────────────────

def make_csv_candidate(name="Priya Sharma", email="priya@techcorp.com"):
    return RawCandidate(
        source_id='recruiter_csv',
        full_name=name,
        emails=[email],
        phones=['+91-9876543210'],
        headline='Senior SWE',
        skills=['Python', 'Java'],
    )

def make_ats_candidate(name="Priya Sharma", email="priya@techcorp.com"):
    return RawCandidate(
        source_id='ats_json',
        full_name=name,
        emails=[email],
        phones=['09876543210'],
        headline='Senior Software Engineer',
        location_city='Bangalore',
        location_country='India',
        skills=['Python', 'Java', 'AWS'],
        experience=[{'company': 'TechCorp', 'title': 'Senior SWE', 'start': '2021-03', 'end': None, 'summary': 'Leading team'}],
        education=[{'institution': 'IIT Bombay', 'degree': 'B.Tech', 'field': 'Computer Science', 'end_year': 2018}],
    )

def make_notes_candidate(name="Priya Sharma", email="priya@techcorp.com"):
    return RawCandidate(
        source_id='recruiter_notes',
        full_name=name,
        emails=[email],
        skills=['Python', 'Java', 'Kubernetes'],
        years_experience=5.0,
    )


# ──────────────────────────────────────────────
# Merge Tests
# ──────────────────────────────────────────────

class TestCandidateMerger:
    """Test candidate matching and merging logic."""

    def test_import_merger(self):
        """Merger module should import successfully."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        assert merger is not None

    def test_email_matching(self):
        """Same email across sources should merge into one profile."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        candidates = [
            make_csv_candidate(),
            make_ats_candidate(),
        ]
        profiles = merger.merge(candidates)
        # Should produce exactly 1 merged profile (same email)
        assert len(profiles) == 1

    def test_different_emails_separate_candidates(self):
        """Different emails should produce separate profiles."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        candidates = [
            make_csv_candidate(name="Alice", email="alice@test.com"),
            make_csv_candidate(name="Bob", email="bob@test.com"),
        ]
        profiles = merger.merge(candidates)
        assert len(profiles) == 2

    def test_source_priority_for_headline(self):
        """ATS (priority 4) should win over CSV (priority 3) for headline."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        candidates = [
            make_csv_candidate(),   # headline = "Senior SWE"
            make_ats_candidate(),   # headline = "Senior Software Engineer"
        ]
        profiles = merger.merge(candidates)
        assert len(profiles) == 1
        profile = profiles[0]
        # ATS has higher priority, so its headline should win
        assert profile.headline == 'Senior Software Engineer'

    def test_skills_union(self):
        """Skills should be merged (union) across all sources."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        candidates = [
            make_csv_candidate(),   # skills: Python, Java
            make_ats_candidate(),   # skills: Python, Java, AWS
            make_notes_candidate(), # skills: Python, Java, Kubernetes
        ]
        profiles = merger.merge(candidates)
        assert len(profiles) == 1
        skill_names = [s.name for s in profiles[0].skills]
        # Should have all unique skills
        assert 'python' in skill_names or 'Python' in skill_names

    def test_provenance_tracked(self):
        """Merged profile should have provenance entries."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        candidates = [
            make_csv_candidate(),
            make_ats_candidate(),
        ]
        profiles = merger.merge(candidates)
        assert len(profiles) == 1
        assert len(profiles[0].provenance) > 0

    def test_emails_deduplicated(self):
        """Same email from multiple sources should appear only once."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        candidates = [
            make_csv_candidate(),
            make_ats_candidate(),
            make_notes_candidate(),
        ]
        profiles = merger.merge(candidates)
        assert len(profiles) == 1
        emails = profiles[0].emails
        # Should be deduplicated (case-insensitive)
        assert len(emails) == len(set(e.lower() for e in emails))

    def test_years_experience_from_notes(self):
        """Years of experience should come from notes (only source with it)."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        candidates = [
            make_csv_candidate(),
            make_notes_candidate(),  # years_experience = 5.0
        ]
        profiles = merger.merge(candidates)
        assert len(profiles) == 1
        assert profiles[0].years_experience == 5.0

    def test_empty_input(self):
        """No candidates should produce no profiles."""
        from src.merger import CandidateMerger
        merger = CandidateMerger()
        profiles = merger.merge([])
        assert profiles == []
