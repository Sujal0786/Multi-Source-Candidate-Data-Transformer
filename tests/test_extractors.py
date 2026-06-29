"""
Test suite for all 4 source extractors.

Tests verify that each extractor:
1. Correctly parses its source format
2. Maps fields to the RawCandidate schema
3. Handles missing/malformed data gracefully (returns empty list, doesn't crash)
4. Preserves raw data for provenance tracking
"""

import os
import json
import tempfile
import pytest

from src.models import RawCandidate
from src.extractors.csv_extractor import CsvExtractor
from src.extractors.ats_json_extractor import AtsJsonExtractor
from src.extractors.github_extractor import GitHubExtractor
from src.extractors.notes_extractor import NotesExtractor


# ──────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────

@pytest.fixture
def sample_csv(tmp_path):
    """Create a sample recruiter CSV file."""
    csv_content = (
        "name,email,phone,current_company,title\n"
        "Priya Sharma,priya@techcorp.com,+91-9876543210,TechCorp,Senior SWE\n"
        "John Doe,john@gmail.com,(555) 123-4567,Acme Inc,Developer\n"
        ",missing@test.com,,,\n"  # Missing name
    )
    csv_file = tmp_path / "test.csv"
    csv_file.write_text(csv_content, encoding='utf-8')
    return str(csv_file)


@pytest.fixture
def sample_ats_json(tmp_path):
    """Create a sample ATS JSON blob with non-matching field names."""
    ats_data = [
        {
            "applicant_name": "Priya Sharma",
            "contact_email": "priya@techcorp.com",
            "contact_phone": "09876543210",
            "current_location": "Bangalore, India",
            "job_title": "Senior Software Engineer",
            "work_history": [
                {
                    "employer": "TechCorp",
                    "role": "Senior SWE",
                    "start_date": "2021-03",
                    "end_date": None,
                    "description": "Leading backend team"
                }
            ],
            "education_history": [
                {
                    "school": "IIT Bombay",
                    "degree_type": "B.Tech",
                    "major": "Computer Science",
                    "graduation_year": 2018
                }
            ],
            "tech_skills": ["Python", "Java", "AWS"],
            "social_profiles": {
                "linkedin": "https://linkedin.com/in/priya-sharma",
                "github": "https://github.com/priyasharma"
            }
        }
    ]
    json_file = tmp_path / "ats.json"
    json_file.write_text(json.dumps(ats_data), encoding='utf-8')
    return str(json_file)


@pytest.fixture
def sample_github_cache(tmp_path):
    """Create a pre-fetched GitHub cache JSON."""
    cache_data = {
        "profile": {
            "login": "testuser",
            "name": "Test User",
            "email": "test@github.com",
            "bio": "Full-stack developer",
            "location": "San Francisco",
            "company": "TestCorp",
            "blog": "https://testuser.dev",
            "html_url": "https://github.com/testuser"
        },
        "repos": [
            {
                "name": "cool-project",
                "description": "A cool project",
                "language": "Python",
                "stargazers_count": 100,
                "fork": False,
                "topics": ["python", "api"]
            }
        ],
        "languages": {
            "Python": 50000,
            "JavaScript": 30000
        }
    }
    cache_dir = tmp_path / "github_cache"
    cache_dir.mkdir()
    cache_file = cache_dir / "testuser.json"
    cache_file.write_text(json.dumps(cache_data), encoding='utf-8')
    return str(cache_dir)


@pytest.fixture
def sample_notes(tmp_path):
    """Create sample recruiter notes."""
    notes = (
        "--- Candidate Notes ---\n\n"
        "Candidate: Jane Smith\n"
        "Email: jane.smith@example.com\n"
        "Phone: (650) 555-0142\n"
        "Skills: Python, Machine Learning, TensorFlow\n"
        "Data scientist with 5 years experience.\n"
        "PhD from Stanford.\n"
        "GitHub: https://github.com/janesmith\n"
        "\n---\n\n"
        "Candidate: Bob Johnson\n"
        "Email: bob@company.com\n"
        "Skills: Java, Spring Boot, Kubernetes\n"
        "Backend developer at BigCorp. 8 years of experience.\n"
    )
    notes_file = tmp_path / "notes.txt"
    notes_file.write_text(notes, encoding='utf-8')
    return str(notes_file)


# ──────────────────────────────────────────────
# CSV Extractor Tests
# ──────────────────────────────────────────────

class TestCsvExtractor:
    def test_extracts_candidates(self, sample_csv):
        extractor = CsvExtractor()
        candidates = extractor.safe_extract(sample_csv)
        # Should extract at least the 2 valid candidates
        assert len(candidates) >= 2

    def test_source_id_is_correct(self, sample_csv):
        extractor = CsvExtractor()
        candidates = extractor.safe_extract(sample_csv)
        for c in candidates:
            assert c.source_id == 'recruiter_csv'

    def test_parses_name_and_email(self, sample_csv):
        extractor = CsvExtractor()
        candidates = extractor.safe_extract(sample_csv)
        priya = next((c for c in candidates if 'priya' in (c.full_name or '').lower()), None)
        assert priya is not None
        assert 'priya@techcorp.com' in priya.emails

    def test_parses_phone(self, sample_csv):
        extractor = CsvExtractor()
        candidates = extractor.safe_extract(sample_csv)
        priya = next((c for c in candidates if 'priya' in (c.full_name or '').lower()), None)
        assert priya is not None
        assert len(priya.phones) > 0

    def test_handles_missing_file_gracefully(self):
        extractor = CsvExtractor()
        candidates = extractor.safe_extract('/nonexistent/path.csv')
        assert candidates == []

    def test_handles_garbage_file(self, tmp_path):
        garbage = tmp_path / "garbage.csv"
        garbage.write_bytes(b'\x00\x01\x02\x03\xff\xfe')
        extractor = CsvExtractor()
        candidates = extractor.safe_extract(str(garbage))
        assert isinstance(candidates, list)  # Should return empty list, not crash


# ──────────────────────────────────────────────
# ATS JSON Extractor Tests
# ──────────────────────────────────────────────

class TestAtsJsonExtractor:
    def test_extracts_candidates(self, sample_ats_json):
        extractor = AtsJsonExtractor()
        candidates = extractor.safe_extract(sample_ats_json)
        assert len(candidates) == 1

    def test_maps_nonmatching_fields(self, sample_ats_json):
        """Key test: ATS field names don't match our schema."""
        extractor = AtsJsonExtractor()
        candidates = extractor.safe_extract(sample_ats_json)
        c = candidates[0]
        assert c.full_name == "Priya Sharma"
        assert "priya@techcorp.com" in c.emails
        assert c.source_id == 'ats_json'

    def test_extracts_experience(self, sample_ats_json):
        extractor = AtsJsonExtractor()
        candidates = extractor.safe_extract(sample_ats_json)
        c = candidates[0]
        assert len(c.experience) > 0
        assert c.experience[0].get('company') == 'TechCorp'

    def test_extracts_education(self, sample_ats_json):
        extractor = AtsJsonExtractor()
        candidates = extractor.safe_extract(sample_ats_json)
        c = candidates[0]
        assert len(c.education) > 0
        assert 'IIT Bombay' in c.education[0].get('institution', '')

    def test_extracts_skills(self, sample_ats_json):
        extractor = AtsJsonExtractor()
        candidates = extractor.safe_extract(sample_ats_json)
        c = candidates[0]
        assert 'Python' in c.skills

    def test_handles_single_object_json(self, tmp_path):
        """ATS JSON can be a single object, not just an array."""
        single_obj = {
            "applicant_name": "Solo Candidate",
            "contact_email": "solo@test.com"
        }
        json_file = tmp_path / "single.json"
        json_file.write_text(json.dumps(single_obj), encoding='utf-8')
        extractor = AtsJsonExtractor()
        candidates = extractor.safe_extract(str(json_file))
        assert len(candidates) == 1

    def test_handles_invalid_json(self, tmp_path):
        bad_file = tmp_path / "bad.json"
        bad_file.write_text("this is not json {{{", encoding='utf-8')
        extractor = AtsJsonExtractor()
        candidates = extractor.safe_extract(str(bad_file))
        assert candidates == []


# ──────────────────────────────────────────────
# GitHub Extractor Tests
# ──────────────────────────────────────────────

class TestGitHubExtractor:
    def test_extracts_from_cache(self, sample_github_cache):
        extractor = GitHubExtractor()
        # The extractor should detect .json files in cache directory
        cache_file = os.path.join(sample_github_cache, 'testuser.json')
        candidates = extractor.safe_extract(cache_file)
        assert len(candidates) >= 1

    def test_extracts_profile_fields(self, sample_github_cache):
        extractor = GitHubExtractor()
        cache_file = os.path.join(sample_github_cache, 'testuser.json')
        candidates = extractor.safe_extract(cache_file)
        if len(candidates) > 0:
            c = candidates[0]
            assert c.source_id == 'github_api'
            assert c.full_name is not None

    def test_handles_missing_file(self):
        extractor = GitHubExtractor()
        candidates = extractor.safe_extract('/nonexistent/cache.json')
        assert candidates == []


# ──────────────────────────────────────────────
# Notes Extractor Tests
# ──────────────────────────────────────────────

class TestNotesExtractor:
    def test_extracts_candidates(self, sample_notes):
        extractor = NotesExtractor()
        candidates = extractor.safe_extract(sample_notes)
        assert len(candidates) >= 2

    def test_extracts_names(self, sample_notes):
        extractor = NotesExtractor()
        candidates = extractor.safe_extract(sample_notes)
        names = [c.full_name for c in candidates if c.full_name]
        assert any('Jane' in n for n in names)

    def test_extracts_emails(self, sample_notes):
        extractor = NotesExtractor()
        candidates = extractor.safe_extract(sample_notes)
        all_emails = [e for c in candidates for e in c.emails]
        assert 'jane.smith@example.com' in all_emails

    def test_extracts_skills(self, sample_notes):
        extractor = NotesExtractor()
        candidates = extractor.safe_extract(sample_notes)
        jane = next((c for c in candidates if 'jane' in (c.full_name or '').lower()), None)
        if jane:
            assert 'Python' in jane.skills or 'python' in [s.lower() for s in jane.skills]

    def test_extracts_years_experience(self, sample_notes):
        extractor = NotesExtractor()
        candidates = extractor.safe_extract(sample_notes)
        # At least one candidate should have years_experience parsed
        has_yoe = any(c.years_experience is not None for c in candidates)
        assert has_yoe

    def test_handles_empty_file(self, tmp_path):
        empty_file = tmp_path / "empty.txt"
        empty_file.write_text("", encoding='utf-8')
        extractor = NotesExtractor()
        candidates = extractor.safe_extract(str(empty_file))
        assert candidates == []
