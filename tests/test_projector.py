"""
Test suite for the configurable output projector.

Tests verify:
1. Field selection (only requested fields appear)
2. Field renaming/remapping (path resolution)
3. Missing value policies (null, omit, error)
4. Confidence and provenance toggle
5. Path resolution (dot notation, array indexing)
"""

import pytest

from src.models import CanonicalProfile, SkillEntry, ProvenanceEntry
from src.projector import OutputProjector


# ──────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────

@pytest.fixture
def sample_profile():
    """Create a sample canonical profile for projection testing."""
    profile = CanonicalProfile(
        candidate_id='test-uuid-123',
        full_name='Priya Sharma',
        emails=['priya@techcorp.com', 'priya.personal@gmail.com'],
        phones=['+919876543210'],
        location={'city': 'Bangalore', 'region': 'Karnataka', 'country': 'IN'},
        links={'linkedin': 'https://linkedin.com/in/priya', 'github': 'https://github.com/priya', 'portfolio': None, 'other': []},
        headline='Senior Software Engineer',
        years_experience=5.0,
        skills=[
            SkillEntry(name='python', confidence=0.95, sources=['ats_json', 'recruiter_csv']),
            SkillEntry(name='java', confidence=0.85, sources=['ats_json']),
            SkillEntry(name='aws', confidence=0.7, sources=['ats_json']),
        ],
        provenance=[
            ProvenanceEntry(field='full_name', source='ats_json', method='direct_extraction'),
            ProvenanceEntry(field='emails', source='recruiter_csv', method='direct_extraction'),
        ],
        overall_confidence=0.87,
    )
    return profile


@pytest.fixture
def default_config():
    """Full schema config."""
    return {
        "fields": [
            {"path": "candidate_id", "type": "string", "required": True},
            {"path": "full_name", "type": "string", "required": True},
            {"path": "emails", "type": "string[]"},
            {"path": "phones", "type": "string[]"},
            {"path": "location", "type": "object"},
            {"path": "skills", "type": "object[]"},
            {"path": "overall_confidence", "type": "number"},
        ],
        "include_confidence": True,
        "include_provenance": True,
        "on_missing": "null"
    }


@pytest.fixture
def custom_config():
    """Custom config with field renaming and selection."""
    return {
        "fields": [
            {"path": "full_name", "type": "string", "required": True},
            {"path": "primary_email", "from": "emails[0]", "type": "string"},
            {"path": "city", "from": "location.city", "type": "string"},
            {"path": "country", "from": "location.country", "type": "string"},
            {"path": "skills", "from": "skills[].name", "type": "string[]"},
        ],
        "include_confidence": False,
        "include_provenance": False,
        "on_missing": "null"
    }


# ──────────────────────────────────────────────
# Projection Tests
# ──────────────────────────────────────────────

class TestOutputProjector:
    def test_default_config_includes_all_fields(self, sample_profile, default_config):
        projector = OutputProjector(default_config)
        result = projector.project(sample_profile)
        assert 'full_name' in result
        assert 'emails' in result
        assert 'candidate_id' in result

    def test_custom_config_renames_fields(self, sample_profile, custom_config):
        projector = OutputProjector(custom_config)
        result = projector.project(sample_profile)
        assert 'primary_email' in result
        assert result['primary_email'] == 'priya@techcorp.com'

    def test_custom_config_extracts_nested_field(self, sample_profile, custom_config):
        projector = OutputProjector(custom_config)
        result = projector.project(sample_profile)
        assert result['city'] == 'Bangalore'
        assert result['country'] == 'IN'

    def test_custom_config_extracts_skill_names(self, sample_profile, custom_config):
        projector = OutputProjector(custom_config)
        result = projector.project(sample_profile)
        assert 'skills' in result
        assert isinstance(result['skills'], list)
        assert 'python' in result['skills']

    def test_confidence_toggle_off(self, sample_profile, custom_config):
        projector = OutputProjector(custom_config)
        result = projector.project(sample_profile)
        # With include_confidence=False, confidence fields should be excluded
        assert 'overall_confidence' not in result

    def test_provenance_toggle_off(self, sample_profile, custom_config):
        projector = OutputProjector(custom_config)
        result = projector.project(sample_profile)
        assert 'provenance' not in result

    def test_on_missing_null(self, sample_profile):
        config = {
            "fields": [
                {"path": "full_name", "type": "string"},
                {"path": "nonexistent_field", "type": "string"},
            ],
            "include_confidence": False,
            "include_provenance": False,
            "on_missing": "null"
        }
        projector = OutputProjector(config)
        result = projector.project(sample_profile)
        assert result.get('nonexistent_field') is None

    def test_on_missing_omit(self, sample_profile):
        config = {
            "fields": [
                {"path": "full_name", "type": "string"},
                {"path": "nonexistent_field", "type": "string"},
            ],
            "include_confidence": False,
            "include_provenance": False,
            "on_missing": "omit"
        }
        projector = OutputProjector(config)
        result = projector.project(sample_profile)
        assert 'nonexistent_field' not in result

    def test_on_missing_error(self, sample_profile):
        config = {
            "fields": [
                {"path": "full_name", "type": "string"},
                {"path": "nonexistent_field", "type": "string", "required": True},
            ],
            "include_confidence": False,
            "include_provenance": False,
            "on_missing": "error"
        }
        projector = OutputProjector(config)
        with pytest.raises(ValueError, match="Required field 'nonexistent_field' is missing"):
            projector.project(sample_profile)

    def test_only_selected_fields_appear(self, sample_profile, custom_config):
        projector = OutputProjector(custom_config)
        result = projector.project(sample_profile)
        # Should only contain fields from the config
        allowed_keys = {f['path'] for f in custom_config['fields']}
        for key in result:
            assert key in allowed_keys, f"Unexpected field '{key}' in output"
