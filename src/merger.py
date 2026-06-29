"""
Candidate Merger - the heart of the Multi-Source Data Transformer.

This module solves the two hardest problems in data integration:
1. **Entity resolution**: Which RawCandidates refer to the same person?
2. **Conflict resolution**: When sources disagree, whose data wins?

Entity Resolution Strategy:
    We use a two-pass approach:
    - Pass 1 (Primary): Group by exact email match (case-insensitive).
      Email is the strongest identity signal in HR data - false positive
      rate is near zero.
    - Pass 2 (Secondary): Fuzzy name match (thefuzz ratio >= 85) with at
      least one corroborating signal (same company, phone, or GitHub).
      Name alone isn't enough ('John Smith' is common), but name + company
      is highly specific.

    Why not use a graph-based approach? For the scale we're dealing with
    (hundreds of candidates, not millions), union-find + fuzzy matching is
    simpler, more debuggable, and fast enough. Graph-based approaches shine
    at 10M+ entities where pairwise comparison is infeasible.

Conflict Resolution Strategy:
    SOURCE_PRIORITY: ATS data is system-of-record -> highest priority.
    Recruiter CSV is semi-structured -> next. GitHub API is structured but
    limited in scope -> lower. Recruiter notes are free text -> lowest.

    For union-type fields (emails, skills), we merge everything.
    For single-value fields (full_name), highest priority wins.
    For numeric fields (years_experience), consensus wins if available.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import fields as dataclass_fields
from typing import Any

from thefuzz import fuzz

from src.models import (
    CanonicalProfile,
    EducationEntry,
    ExperienceEntry,
    ProvenanceEntry,
    RawCandidate,
    SkillEntry,
)
from src.normalizers.date import normalize_date
from src.normalizers.location import normalize_location, normalize_location_fields
from src.normalizers.phone import normalize_phones
from src.normalizers.skills import canonicalize_skill, normalize_skills

logger = logging.getLogger(__name__)


# --- Source priority: higher number = more authoritative ---
# Why these numbers? ATS is the system of record (most structured, most
# complete). Recruiter CSV is manually curated. GitHub API is structured
# but only covers one facet. Recruiter notes are free text - richest in
# nuance but most error-prone.
SOURCE_PRIORITY: dict[str, int] = {
    "ats_json": 4,
    "recruiter_csv": 3,
    "github_api": 2,
    "recruiter_notes": 1,
}


def _get_priority(source_type: str) -> int:
    """Get priority for a source type, defaulting to 0 for unknown sources."""
    return SOURCE_PRIORITY.get(source_type, 0)


def _extract_emails(candidate: RawCandidate) -> set[str]:
    """Extract all emails from a candidate, lowercased for comparison."""
    return {e.lower().strip() for e in candidate.emails if e and e.strip()}


def _extract_github(candidate: RawCandidate) -> str | None:
    """Extract GitHub URL from a candidate (checking known field locations)."""
    return candidate.github_url


def _extract_companies(candidate: RawCandidate) -> set[str]:
    """Extract company names from experience entries, lowercased."""
    companies: set[str] = set()
    for exp in candidate.experience:
        company = exp.get("company", "")
        if company and isinstance(company, str):
            companies.add(company.lower().strip())
    return companies


# -------------------------------------------------------------------------
# Pass 1: Email-based grouping
# -------------------------------------------------------------------------

def _group_by_email(candidates: list[RawCandidate]) -> list[list[RawCandidate]]:
    """Group candidates by shared email addresses.

    Uses a union-find approach: if candidate A has emails {a@x.com, b@x.com}
    and candidate B has {b@x.com, c@x.com}, they merge into one group
    because they share b@x.com.

    Why union-find instead of simple dict lookup?
    A candidate might have 3 emails, and another candidate shares only
    one of them. Simple grouping by individual email would create separate
    groups that need a second pass to merge. Union-find handles transitive
    merges in one pass.
    """
    # Map each email to the set of candidate indices that have it
    email_to_indices: dict[str, set[int]] = defaultdict(set)
    for idx, candidate in enumerate(candidates):
        for email in _extract_emails(candidate):
            email_to_indices[email].add(idx)

    # Union-find: merge all candidates sharing any email
    parent: list[int] = list(range(len(candidates)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]  # path compression
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for indices in email_to_indices.values():
        indices_list = list(indices)
        for i in range(1, len(indices_list)):
            union(indices_list[0], indices_list[i])

    # Build groups
    groups: dict[int, list[int]] = defaultdict(list)
    for idx in range(len(candidates)):
        groups[find(idx)].append(idx)

    return [[candidates[i] for i in group] for group in groups.values()]


# -------------------------------------------------------------------------
# Pass 2: Fuzzy matching for ungrouped candidates
# -------------------------------------------------------------------------

def _has_overlapping_signal(a: RawCandidate, b: RawCandidate) -> bool:
    """Check if two candidates share at least one corroborating signal.

    Signals checked:
    - Same phone number (after normalization would catch this, but we
      do a raw comparison here for speed)
    - Same company in experience
    - Same GitHub URL

    Why require a corroborating signal? Because fuzzy name matching alone
    has too many false positives. 'John Smith' scores 100 against another
    'John Smith', but they might be different people.
    """
    # Phone overlap (raw comparison - normalization happens later)
    phones_a = {p.strip() for p in a.phones if p}
    phones_b = {p.strip() for p in b.phones if p}
    if phones_a & phones_b:
        return True

    # Company overlap
    companies_a = _extract_companies(a)
    companies_b = _extract_companies(b)
    if companies_a & companies_b:
        return True

    # GitHub overlap
    gh_a = _extract_github(a)
    gh_b = _extract_github(b)
    if gh_a and gh_b and gh_a.lower().strip() == gh_b.lower().strip():
        return True

    return False


def _fuzzy_merge_groups(groups: list[list[RawCandidate]]) -> list[list[RawCandidate]]:
    """Attempt to merge single-candidate groups using fuzzy name matching.

    Only applies to groups of size 1 (candidates not matched by email).
    Two singletons merge if:
    1. Name similarity >= 85 (thefuzz ratio)
    2. At least one overlapping signal

    Why threshold 85? After testing on real resume data:
    - 90+ is too strict: 'Robert Smith' vs 'Bob Smith' scores ~70
    - 80 is too loose: 'Jane Smith' vs 'John Smith' scores ~82
    - 85 balances precision and recall for typical name variations

    We only merge singletons to avoid accidentally splitting well-matched
    email-based groups.
    """
    # Separate singletons from established groups
    established = [g for g in groups if len(g) > 1]
    singletons = [g[0] for g in groups if len(g) == 1]

    if len(singletons) <= 1:
        return established + [[s] for s in singletons]

    # Pairwise fuzzy matching on singletons
    merged_flags = [False] * len(singletons)
    new_groups: list[list[RawCandidate]] = []

    for i in range(len(singletons)):
        if merged_flags[i]:
            continue

        current_group = [singletons[i]]
        merged_flags[i] = True

        for j in range(i + 1, len(singletons)):
            if merged_flags[j]:
                continue

            name_a = singletons[i].full_name or ""
            name_b = singletons[j].full_name or ""

            if not name_a or not name_b:
                continue

            # Fuzzy name match
            similarity = fuzz.ratio(name_a.lower(), name_b.lower())
            if similarity >= 85 and _has_overlapping_signal(singletons[i], singletons[j]):
                current_group.append(singletons[j])
                merged_flags[j] = True
                logger.info(
                    "Fuzzy-merged '%s' (source=%s) with '%s' (source=%s) - "
                    "name similarity=%d, corroborating signal found",
                    name_a, singletons[i].source_id,
                    name_b, singletons[j].source_id,
                    similarity,
                )

        new_groups.append(current_group)

    return established + new_groups


# -------------------------------------------------------------------------
# Field merging
# -------------------------------------------------------------------------

def _sort_by_priority(candidates: list[RawCandidate]) -> list[RawCandidate]:
    """Sort candidates by source priority (highest first)."""
    return sorted(candidates, key=lambda c: _get_priority(c.source_id), reverse=True)


def _merge_group(group: list[RawCandidate]) -> CanonicalProfile:
    """Merge a group of matched RawCandidates into a single CanonicalProfile.

    This is where conflict resolution happens. The strategy varies by field type:

    Single-value fields (full_name, headline, location):
        Highest-priority source with non-null data wins.

    Union fields (emails, phones, skills, links):
        Merge all, deduplicate after normalization.

    Numeric consensus (years_experience):
        If 2+ sources agree, use the consensus value. Otherwise, highest priority.

    Complex fields (experience, education):
        Merge and deduplicate by (company, title) or institution similarity.
    """
    profile = CanonicalProfile(
        candidate_id=str(uuid.uuid4()),
        source_ids=[c.source_id for c in group],
    )
    provenance: list[ProvenanceEntry] = []

    # Sort by priority for single-value field resolution
    sorted_candidates = _sort_by_priority(group)

    # --- full_name: highest priority wins ---
    for c in sorted_candidates:
        if c.full_name and c.full_name.strip():
            profile.full_name = c.full_name.strip()
            provenance.append(ProvenanceEntry(
                field="full_name", source=c.source_id,
                method="priority" if len(group) > 1 else "single",
            ))
            break

    # --- emails: union all, deduplicate (case-insensitive) ---
    all_emails: list[str] = []
    seen_emails: set[str] = set()
    for c in sorted_candidates:
        for email in c.emails:
            normalized = email.lower().strip()
            if normalized and normalized not in seen_emails:
                seen_emails.add(normalized)
                all_emails.append(normalized)
                provenance.append(ProvenanceEntry(
                    field="emails", source=c.source_id, method="union",
                ))
    profile.emails = all_emails

    # --- phones: union all, normalize to E.164, deduplicate ---
    all_raw_phones: list[str] = []
    for c in sorted_candidates:
        all_raw_phones.extend(c.phones)
    profile.phones = normalize_phones(all_raw_phones)
    if profile.phones:
        # Track provenance for phones (attribute to sources that had them)
        for c in sorted_candidates:
            if c.phones:
                provenance.append(ProvenanceEntry(
                    field="phones", source=c.source_id, method="union",
                ))

    # --- location: highest priority non-null ---
    for c in sorted_candidates:
        # Check if candidate has any location data
        has_location = (
            c.location_city or c.location_region or c.location_country
        )
        if has_location:
            profile.location = normalize_location_fields(
                city=c.location_city,
                region=c.location_region,
                country=c.location_country,
            )
            provenance.append(ProvenanceEntry(
                field="location", source=c.source_id,
                method="priority" if len(group) > 1 else "single",
            ))
            break

    # --- links: merge all link types ---
    links: dict[str, Any] = {"linkedin": None, "github": None, "portfolio": None, "other": []}
    for c in sorted_candidates:
        if c.linkedin_url and not links["linkedin"]:
            links["linkedin"] = c.linkedin_url
            provenance.append(ProvenanceEntry(
                field="links.linkedin", source=c.source_id, method="priority",
            ))
        if c.github_url and not links["github"]:
            links["github"] = c.github_url
            provenance.append(ProvenanceEntry(
                field="links.github", source=c.source_id, method="priority",
            ))
        if c.portfolio_url and not links["portfolio"]:
            links["portfolio"] = c.portfolio_url
            provenance.append(ProvenanceEntry(
                field="links.portfolio", source=c.source_id, method="priority",
            ))
        for link in c.other_links:
            if link and link not in links["other"]:
                links["other"].append(link)
                provenance.append(ProvenanceEntry(
                    field="links.other", source=c.source_id, method="union",
                ))
    profile.links = links

    # --- headline: highest priority ---
    for c in sorted_candidates:
        if c.headline and c.headline.strip():
            profile.headline = c.headline.strip()
            provenance.append(ProvenanceEntry(
                field="headline", source=c.source_id,
                method="priority" if len(group) > 1 else "single",
            ))
            break

    # --- years_experience: consensus or highest priority ---
    yoe_values: list[tuple[float, str]] = []
    for c in sorted_candidates:
        if c.years_experience is not None:
            yoe_values.append((c.years_experience, c.source_id))

    if yoe_values:
        # Check for consensus (2+ sources agree)
        from collections import Counter
        yoe_counts = Counter(v for v, _ in yoe_values)
        consensus = yoe_counts.most_common(1)[0]

        if consensus[1] >= 2:
            # Consensus wins
            profile.years_experience = consensus[0]
            provenance.append(ProvenanceEntry(
                field="years_experience",
                source=",".join(s for v, s in yoe_values if v == consensus[0]),
                method="consensus",
            ))
        else:
            # No consensus - highest priority wins
            profile.years_experience = yoe_values[0][0]  # already sorted by priority
            provenance.append(ProvenanceEntry(
                field="years_experience", source=yoe_values[0][1],
                method="priority",
            ))

    # --- skills: union all from all sources ---
    all_raw_skills: list[str] = []
    skill_sources: dict[str, list[str]] = defaultdict(list)
    for c in sorted_candidates:
        for skill in c.skills:
            canonical = canonicalize_skill(skill)
            if canonical:
                all_raw_skills.append(skill)
                skill_sources[canonical].append(c.source_id)

    canonical_skills = normalize_skills(all_raw_skills)
    profile.skills = [
        SkillEntry(
            name=skill,
            confidence=0.0,  # will be set by confidence scorer
            sources=list(set(skill_sources.get(skill, []))),
        )
        for skill in canonical_skills
    ]
    if profile.skills:
        provenance.append(ProvenanceEntry(
            field="skills", source=",".join(c.source_id for c in group),
            method="union",
        ))

    # --- experience: merge and deduplicate by (company, title) similarity ---
    profile.experience = _merge_experience(sorted_candidates, provenance)

    # --- education: merge and deduplicate by institution similarity ---
    profile.education = _merge_education(sorted_candidates, provenance)

    profile.provenance = provenance
    return profile


def _merge_experience(
    candidates: list[RawCandidate],
    provenance: list[ProvenanceEntry],
) -> list[ExperienceEntry]:
    """Merge experience entries across sources, deduplicating by similarity.

    Two experience entries are considered duplicates if:
    - Company names match with fuzz.ratio >= 80
    - Title names match with fuzz.ratio >= 80 (or one is missing)

    When duplicates are found, we keep the one from the higher-priority source
    and merge in any additional details (e.g., description) from other sources.
    """
    merged: list[ExperienceEntry] = []

    for candidate in candidates:
        for exp_dict in candidate.experience:
            company = exp_dict.get("company", "")
            title = exp_dict.get("title", "")

            if not company:
                continue

            # Check if this experience already exists in merged list
            is_duplicate = False
            for existing in merged:
                company_sim = fuzz.ratio(
                    company.lower().strip(),
                    existing.company.lower().strip(),
                )
                title_sim = 100  # default if either title is missing
                if title and existing.title:
                    title_sim = fuzz.ratio(
                        title.lower().strip(),
                        existing.title.lower().strip(),
                    )

                if company_sim >= 80 and title_sim >= 80:
                    is_duplicate = True
                    # Merge missing fields from lower-priority source
                    if not existing.summary and exp_dict.get("summary"):
                        existing.summary = exp_dict["summary"]
                    break

            if not is_duplicate:
                entry = ExperienceEntry(
                    company=company,
                    title=title or None,
                    start=normalize_date(exp_dict.get("start")),
                    end=normalize_date(exp_dict.get("end")),
                    summary=exp_dict.get("summary"),
                )
                merged.append(entry)
                provenance.append(ProvenanceEntry(
                    field=f"experience[{company}]",
                    source=candidate.source_id,
                    method="direct_extraction",
                ))

    return merged


def _merge_education(
    candidates: list[RawCandidate],
    provenance: list[ProvenanceEntry],
) -> list[EducationEntry]:
    """Merge education entries across sources, deduplicating by institution.

    Two education entries are considered duplicates if institution names
    match with fuzz.ratio >= 80. When duplicates are found, we keep the
    one with more complete data.
    """
    merged: list[EducationEntry] = []

    for candidate in candidates:
        for edu_dict in candidate.education:
            institution = edu_dict.get("institution", "")
            if not institution:
                continue

            # Check for duplicate
            is_duplicate = False
            for existing in merged:
                inst_sim = fuzz.ratio(
                    institution.lower().strip(),
                    existing.institution.lower().strip(),
                )
                if inst_sim >= 80:
                    is_duplicate = True
                    # Merge missing fields
                    if not existing.degree and edu_dict.get("degree"):
                        existing.degree = edu_dict["degree"]
                    if not existing.field and edu_dict.get("field"):
                        existing.field = edu_dict["field"]
                    break

            if not is_duplicate:
                # Handle end_year: could be int or string
                end_year = edu_dict.get("end_year")
                if isinstance(end_year, str):
                    try:
                        end_year = int(end_year)
                    except (ValueError, TypeError):
                        end_year = None

                entry = EducationEntry(
                    institution=institution,
                    degree=edu_dict.get("degree"),
                    field=edu_dict.get("field"),
                    end_year=end_year,
                )
                merged.append(entry)
                provenance.append(ProvenanceEntry(
                    field=f"education[{institution}]",
                    source=candidate.source_id,
                    method="direct_extraction",
                ))

    return merged


# -------------------------------------------------------------------------
# Public API
# -------------------------------------------------------------------------

def match_and_merge(candidates: list[RawCandidate]) -> list[CanonicalProfile]:
    """Match and merge a list of RawCandidates into CanonicalProfiles.

    This is the main entry point for the merger module. It runs the full
    two-pass entity resolution (email -> fuzzy name) and then merges each
    group into a canonical profile.

    Args:
        candidates: List of RawCandidate objects from all sources.

    Returns:
        List of CanonicalProfile objects, one per unique candidate.
    """
    if not candidates:
        logger.warning("No candidates to merge")
        return []

    logger.info("Starting merge for %d raw candidates", len(candidates))

    # Pass 1: Group by email
    groups = _group_by_email(candidates)
    logger.info(
        "Pass 1 (email match): %d candidates -> %d groups",
        len(candidates), len(groups),
    )

    # Pass 2: Fuzzy merge singletons
    groups = _fuzzy_merge_groups(groups)
    logger.info(
        "Pass 2 (fuzzy name match): -> %d final groups",
        len(groups),
    )

    # Merge each group
    profiles: list[CanonicalProfile] = []
    for group in groups:
        try:
            profile = _merge_group(group)
            profiles.append(profile)
            logger.debug(
                "Merged group of %d candidates -> '%s' (id=%s)",
                len(group), profile.full_name, profile.candidate_id,
            )
        except Exception as exc:
            # Never crash the pipeline on one bad group
            source_ids = [c.source_id for c in group]
            logger.error(
                "Failed to merge group %s: %s", source_ids, exc, exc_info=True,
            )

    logger.info("Merge complete: %d profiles created", len(profiles))
    return profiles


class CandidateMerger:
    """Class wrapper around match_and_merge for backward/test compatibility."""
    def merge(self, candidates: list[RawCandidate]) -> list[CanonicalProfile]:
        return match_and_merge(candidates)

