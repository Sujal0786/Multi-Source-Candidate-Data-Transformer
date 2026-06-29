"""
Confidence Scoring Engine - quantifies how much we trust each field.

Why confidence scoring matters:
    A candidate profile merged from 4 sources where all agree on the name
    is more trustworthy than one from a single recruiter note. Confidence
    scores let downstream consumers (recruiters, ML models) weight their
    decisions appropriately.

Scoring model:
    We use a source-weighted scoring model with agreement bonuses:

    1. base_confidence = weight of the source that provided the field value
    2. agreement_bonus = +0.1 per additional source that agrees (capped at 1.0)

    This is deliberately simple and interpretable. ML-based confidence models
    are more accurate but require training data we don't have, and they're
    harder to debug when a recruiter asks "why is this 0.6?"

Source weights rationale:
    - ats_json (0.9): System of record, structured data, rarely wrong
    - recruiter_csv (0.8): Semi-structured, human-curated
    - github_api (0.7): Automated and accurate but narrow scope
    - recruiter_notes (0.5): Rich but error-prone free text

    None of these are 1.0 because every source can be wrong. Even ATS data
    has typos and stale information.
"""

from __future__ import annotations

import logging
from collections import Counter

from src.models import CanonicalProfile, SkillEntry

logger = logging.getLogger(__name__)


# --- Source reliability weights ---
SOURCE_WEIGHTS: dict[str, float] = {
    "ats_json": 0.9,
    "recruiter_csv": 0.8,
    "github_api": 0.7,
    "recruiter_notes": 0.5,
}

# Default weight for unknown sources - conservative
_DEFAULT_WEIGHT: float = 0.3


def _get_weight(source_id: str) -> float:
    """Get the confidence weight for a source, defaulting conservatively."""
    return SOURCE_WEIGHTS.get(source_id, _DEFAULT_WEIGHT)


def _find_source_for_field(
    profile: CanonicalProfile, field_name: str
) -> str | None:
    """Find which source contributed a specific field.

    Looks through the provenance chain to identify the primary source
    for a given field. Returns the first (highest-priority) match.
    """
    for prov in profile.provenance:
        if prov.field == field_name:
            # Source might be comma-separated for consensus/union fields
            return prov.source.split(",")[0].strip()
    return None


def _count_source_agreements(
    profile: CanonicalProfile, field_name: str
) -> int:
    """Count how many sources contributed to a field (for agreement bonus).

    For union fields (emails, skills), each source that contributed gets
    counted. For single-value fields, we count sources that had the same
    value (tracked in provenance).
    """
    count = 0
    for prov in profile.provenance:
        if prov.field == field_name or prov.field.startswith(f"{field_name}"):
            # Count unique sources
            sources = prov.source.split(",")
            count += len(sources)
    return count


def score_field(
    profile: CanonicalProfile,
    field_name: str,
    field_value: object,
) -> float:
    """Score confidence for a single field.

    Algorithm:
    1. If the field is null/empty -> confidence = 0.0
    2. Find the source that provided it -> base = SOURCE_WEIGHTS[source]
    3. Count agreeing sources -> bonus = (agreeing - 1) * 0.1
    4. confidence = min(base + bonus, 1.0)

    Args:
        profile: The canonical profile being scored.
        field_name: Name of the field (e.g., 'full_name', 'emails').
        field_value: The actual field value (for null checking).

    Returns:
        Confidence score between 0.0 and 1.0.
    """
    # Null/empty check
    if field_value is None:
        return 0.0
    if isinstance(field_value, (list, dict)) and not field_value:
        return 0.0
    if isinstance(field_value, str) and not field_value.strip():
        return 0.0

    # Find the primary source
    source = _find_source_for_field(profile, field_name)
    if source:
        base = _get_weight(source)
    else:
        # No provenance found - use average weight (shouldn't happen in practice)
        base = sum(SOURCE_WEIGHTS.values()) / len(SOURCE_WEIGHTS)

    # Agreement bonus
    agreement_count = _count_source_agreements(profile, field_name)
    bonus = max(0, (agreement_count - 1)) * 0.1

    confidence = min(base + bonus, 1.0)
    return round(confidence, 3)


def score_skills(
    profile: CanonicalProfile,
    total_sources: int,
) -> list[SkillEntry]:
    """Score confidence for each skill based on source coverage.

    Skill confidence formula:
        confidence = (sources_mentioning / total_sources) * max_source_weight

    Why this formula?
    A skill mentioned by all 4 sources is almost certainly real.
    A skill mentioned by only one (especially a low-priority one) is suspect.
    Weighting by max_source_weight accounts for source reliability - a skill
    confirmed by ATS data is more trustworthy than one from recruiter notes.

    Args:
        profile: The canonical profile with unscored skills.
        total_sources: Total number of sources for this candidate.

    Returns:
        Updated list of SkillEntry objects with confidence scores filled in.
    """
    if total_sources == 0:
        return profile.skills

    scored_skills: list[SkillEntry] = []
    for skill in profile.skills:
        source_count = len(skill.sources)
        max_weight = max((_get_weight(s) for s in skill.sources), default=_DEFAULT_WEIGHT)

        # Coverage ratio   max source weight
        coverage = source_count / total_sources
        confidence = min(coverage * max_weight, 1.0)

        scored_skills.append(SkillEntry(
            name=skill.name,
            confidence=round(confidence, 3),
            sources=skill.sources,
        ))

    return scored_skills


def compute_overall_confidence(field_confidences: dict[str, float]) -> float:
    """Compute the overall profile confidence as a weighted average.

    Field weights:
        Not all fields matter equally. Having a confident 'full_name' is
        more important than a confident 'headline'. We use these weights:

        - full_name: 2.0 (identity-critical)
        - emails: 2.0 (identity-critical)
        - skills: 1.5 (core matching signal)
        - experience: 1.5 (core matching signal)
        - phones: 1.0
        - location: 1.0
        - education: 1.0
        - headline: 0.5
        - years_experience: 0.5

    Args:
        field_confidences: Dict of field_name -> confidence score.

    Returns:
        Overall confidence score between 0.0 and 1.0.
    """
    field_weights: dict[str, float] = {
        "full_name": 2.0,
        "emails": 2.0,
        "skills": 1.5,
        "experience": 1.5,
        "phones": 1.0,
        "location": 1.0,
        "education": 1.0,
        "headline": 0.5,
        "years_experience": 0.5,
        "links": 0.5,
    }

    weighted_sum = 0.0
    total_weight = 0.0

    for field_name, confidence in field_confidences.items():
        weight = field_weights.get(field_name, 1.0)
        weighted_sum += confidence * weight
        total_weight += weight

    if total_weight == 0:
        return 0.0

    return round(weighted_sum / total_weight, 3)


def score_profile(profile: CanonicalProfile) -> CanonicalProfile:
    """Score all fields in a CanonicalProfile and compute overall confidence.

    This is the main entry point for confidence scoring. It:
    1. Scores each individual field
    2. Scores all skills
    3. Computes the weighted overall confidence
    4. Updates the profile in-place and returns it

    Args:
        profile: A merged CanonicalProfile (from the merger stage).

    Returns:
        The same profile with field_confidence dict and overall_confidence updated.
    """
    total_sources = len(profile.source_ids)

    # Score individual fields
    field_confidences: dict[str, float] = {}

    # Scalar/simple fields
    field_confidences["full_name"] = score_field(profile, "full_name", profile.full_name)
    field_confidences["emails"] = score_field(profile, "emails", profile.emails)
    field_confidences["phones"] = score_field(profile, "phones", profile.phones)
    field_confidences["location"] = score_field(profile, "location", profile.location)
    field_confidences["links"] = score_field(profile, "links", profile.links)
    field_confidences["headline"] = score_field(profile, "headline", profile.headline)
    field_confidences["years_experience"] = score_field(
        profile, "years_experience", profile.years_experience,
    )

    # Complex fields
    field_confidences["experience"] = score_field(profile, "experience", profile.experience)
    field_confidences["education"] = score_field(profile, "education", profile.education)

    # Skills - special scoring
    profile.skills = score_skills(profile, total_sources)
    if profile.skills:
        # Average skill confidence as the "skills" field confidence
        avg_skill_conf = sum(s.confidence for s in profile.skills) / len(profile.skills)
        field_confidences["skills"] = round(avg_skill_conf, 3)
    else:
        field_confidences["skills"] = 0.0

    # Compute overall
    profile.field_confidence = field_confidences
    profile.overall_confidence = compute_overall_confidence(field_confidences)

    logger.debug(
        "Scored profile '%s': overall_confidence=%.3f, field_scores=%s",
        profile.full_name, profile.overall_confidence, field_confidences,
    )

    return profile
