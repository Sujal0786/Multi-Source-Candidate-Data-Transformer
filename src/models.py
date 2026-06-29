"""
Core data models for the Multi-Source Candidate Data Transformer.

Design Philosophy:
    We use Python dataclasses rather than plain dicts for three reasons:
    1. **Type safety** - IDE autocomplete and static analysis catch bugs early.
    2. **Self-documenting** - field names + types serve as living documentation.
    3. **Immutable defaults** - `field(default_factory=...)` avoids the mutable
       default argument trap that plagues dict-based schemas.

Architecture Overview:
    The pipeline flows through three data representations:
    
    Source File  ->  RawCandidate  ->  CanonicalProfile  ->  JSON output
                    (per-source)      (merged & normalized)

    * RawCandidate: Loose, nullable intermediate form. Each extractor produces
      one or more of these from a single source. Fields are intentionally broad
      so that *any* source can populate *any* subset without validation.
    
    * CanonicalProfile: The "golden record." After merging and normalization,
      this is the single canonical view of a candidate, enriched with
      provenance metadata and confidence scores.

    Supporting models (SkillEntry, ExperienceEntry, etc.) use dedicated classes
    instead of dicts so downstream code never has to guess key names.
"""

from dataclasses import dataclass, field
from typing import Optional
import uuid


# ---------------------------------------------------------------------------
# Intermediate representation (one per source per candidate)
# ---------------------------------------------------------------------------

@dataclass
class RawCandidate:
    """Intermediate representation from a single source.

    Each extractor produces one or more of these. Fields are intentionally
    Optional/empty-list so partial data from any source is valid.

    Why `raw_data`?
        Preserving the original payload enables provenance tracking and
        debugging without re-parsing the source file.
    """

    source_id: str  # e.g., 'recruiter_csv', 'ats_json', 'github_api', 'recruiter_notes'

    full_name: Optional[str] = None
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)

    # Location split into granular fields so normalizers can reassemble
    location_city: Optional[str] = None
    location_region: Optional[str] = None
    location_country: Optional[str] = None

    # Links - separated by "known" platforms vs. catch-all
    linkedin_url: Optional[str] = None
    github_url: Optional[str] = None
    portfolio_url: Optional[str] = None
    other_links: list[str] = field(default_factory=list)

    headline: Optional[str] = None
    years_experience: Optional[float] = None

    skills: list[str] = field(default_factory=list)

    # Experience & education stored as dicts at this stage because source
    # schemas vary wildly; we defer structured parsing to the normalizer.
    experience: list[dict] = field(default_factory=list)   # {company, title, start, end, summary}
    education: list[dict] = field(default_factory=list)    # {institution, degree, field, end_year}

    raw_data: dict = field(default_factory=dict)  # original payload for provenance


# ---------------------------------------------------------------------------
# Structured entries for the canonical profile
# ---------------------------------------------------------------------------

@dataclass
class SkillEntry:
    """A skill with confidence score and source attribution.

    Why confidence + sources?
        When multiple sources mention the same skill the confidence rises,
        and we keep an audit trail of *which* sources contributed.
    """

    name: str
    confidence: float  # 0.0   1.0
    sources: list[str] = field(default_factory=list)


@dataclass
class ExperienceEntry:
    """Normalized work-experience record.

    Dates use YYYY-MM strings (not datetime) because many sources only
    provide month-level precision, and we avoid lossy coercion.
    """

    company: str
    title: Optional[str] = None
    start: Optional[str] = None   # YYYY-MM
    end: Optional[str] = None     # YYYY-MM or None for "current"
    summary: Optional[str] = None


@dataclass
class EducationEntry:
    """Normalized education record."""

    institution: str
    degree: Optional[str] = None
    field: Optional[str] = None
    end_year: Optional[int] = None


@dataclass
class ProvenanceEntry:
    """Tracks where each piece of merged data came from.

    Why explicit provenance?
        In recruiter workflows, knowing *why* a datum appears (and from which
        source) builds trust and allows manual override when sources conflict.
    """

    field: str    # canonical field name, e.g. 'full_name', 'skills'
    source: str   # source_id that contributed this value
    method: str   # e.g., 'direct_extraction', 'regex_parse', 'api_fetch', 'fuzzy_merge'


# ---------------------------------------------------------------------------
# Final merged profile
# ---------------------------------------------------------------------------

@dataclass
class CanonicalProfile:
    """The "golden record" - a single, merged, normalized view of a candidate.

    Design Decisions:
        * `candidate_id` is a UUID4 generated at creation time.  Deterministic
          IDs (e.g., hash of email) were considered but rejected because two
          profiles might share an email yet represent different people.
        * `location` and `links` are dicts rather than flat fields to keep the
          JSON output nested and human-readable.
        * `overall_confidence` is a pipeline-computed score (0 1) reflecting
          how much data we have and how well sources agree.
    """

    candidate_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    full_name: Optional[str] = None
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)  # E.164 format after normalization

    location: dict = field(default_factory=lambda: {
        'city': None,
        'region': None,
        'country': None,
    })
    links: dict = field(default_factory=lambda: {
        'linkedin': None,
        'github': None,
        'portfolio': None,
        'other': [],
    })

    headline: Optional[str] = None
    years_experience: Optional[float] = None

    skills: list[SkillEntry] = field(default_factory=list)
    experience: list[ExperienceEntry] = field(default_factory=list)
    education: list[EducationEntry] = field(default_factory=list)
    provenance: list[ProvenanceEntry] = field(default_factory=list)

    overall_confidence: float = 0.0
    source_ids: list[str] = field(default_factory=list)

    # -- serialization -------------------------------------------------------

    def to_dict(self) -> dict:
        """Convert to a plain dict suitable for ``json.dumps``.

        We hand-roll this instead of using ``dataclasses.asdict`` because
        ``asdict`` deep-copies *everything* recursively and is ~3x slower
        for nested structures.  It also doesn't let us apply formatting
        (e.g., rounding confidence).
        """
        return {
            'candidate_id': self.candidate_id,
            'full_name': self.full_name,
            'emails': self.emails,
            'phones': self.phones,
            'location': self.location,
            'links': self.links,
            'headline': self.headline,
            'years_experience': self.years_experience,
            'skills': [
                {'name': s.name, 'confidence': s.confidence, 'sources': s.sources}
                for s in self.skills
            ],
            'experience': [
                {
                    'company': e.company,
                    'title': e.title,
                    'start': e.start,
                    'end': e.end,
                    'summary': e.summary,
                }
                for e in self.experience
            ],
            'education': [
                {
                    'institution': e.institution,
                    'degree': e.degree,
                    'field': e.field,
                    'end_year': e.end_year,
                }
                for e in self.education
            ],
            'provenance': [
                {'field': p.field, 'source': p.source, 'method': p.method}
                for p in self.provenance
            ],
            'overall_confidence': round(self.overall_confidence, 3),
        }
