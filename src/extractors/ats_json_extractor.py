"""
ATS JSON Extractor - parses Applicant Tracking System exports.

Why a separate extractor for JSON?
    ATS platforms (Greenhouse, Lever, Workday, etc.) each use their own
    proprietary schema.  Field names rarely match our canonical model:

        ATS field              ->  Our field
                                              
        applicant_name         ->  full_name
        contact_email          ->  emails
        contact_phone          ->  phones
        current_location       ->  location_*
        job_title              ->  headline
        work_history[]         ->  experience
             employer          ->  company
             role              ->  title
             start_date        ->  start
             end_date          ->  end
             description       ->  summary
        education_history[]    ->  education
             school            ->  institution
             degree_type       ->  degree
             major             ->  field
             graduation_year   ->  end_year
        tech_skills[]          ->  skills
        social_profiles{}      ->  links

    This extractor isolates all that mapping logic so the rest of the pipeline
    stays source-agnostic.

Input Flexibility:
    The JSON payload may be a single object or an array of objects.  We
    normalize to a list up front.
"""

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.extractors.base import BaseExtractor
from src.models import RawCandidate

logger = logging.getLogger(__name__)


class ATSJSONExtractor(BaseExtractor):
    """Extracts candidate data from ATS JSON exports.

    Handles:
        * Single-object and array payloads.
        * Deeply nested structures (work_history, education_history).
        * Missing or null fields at every level.
        * Malformed JSON (logs warning, returns empty list).

    Usage:
        extractor = ATSJSONExtractor()
        candidates = extractor.safe_extract('ats_export.json')
    """

    SOURCE_ID: str = 'ats_json'

    def extract(self, source_path: str) -> List[RawCandidate]:
        """Parse an ATS JSON file into ``RawCandidate`` objects.

        Args:
            source_path: Path to the JSON file.

        Returns:
            List of ``RawCandidate`` - one per applicant record.
        """
        path = Path(source_path)
        if not path.exists():
            logger.warning('[%s] File not found: %s', self.SOURCE_ID, source_path)
            return []

        raw_text = path.read_text(encoding='utf-8-sig')  # BOM-safe
        if not raw_text.strip():
            logger.warning('[%s] File is empty: %s', self.SOURCE_ID, source_path)
            return []

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            logger.warning('[%s] Invalid JSON in %s: %s', self.SOURCE_ID, source_path, exc)
            return []

        # Normalize to a list - support both single-object and array formats
        records: List[Dict[str, Any]] = data if isinstance(data, list) else [data]

        candidates: List[RawCandidate] = []
        for idx, record in enumerate(records):
            if not isinstance(record, dict):
                logger.debug('[%s] Skipping non-dict entry at index %d', self.SOURCE_ID, idx)
                continue

            candidate = self._record_to_candidate(record)
            if candidate is not None:
                candidates.append(candidate)

        return candidates

    # -- Mapping logic -------------------------------------------------------

    def _record_to_candidate(self, rec: Dict[str, Any]) -> Optional[RawCandidate]:
        """Map a single ATS JSON object to a ``RawCandidate``.

        Every field access uses ``.get()`` with safe defaults so missing
        keys never raise.
        """
        # Guard: skip completely empty records
        if not rec:
            return None

        # -- Name (try multiple possible field names) -----------------------
        full_name = self._first_truthy(rec, [
            'applicant_name', 'candidate_name', 'full_name', 'name',
        ])

        # -- Contact info ---------------------------------------------------
        emails = self._to_string_list(rec, [
            'contact_email', 'email', 'emails', 'candidate_email',
        ])
        phones = self._to_string_list(rec, [
            'contact_phone', 'phone', 'phones', 'telephone',
        ])

        # -- Location -------------------------------------------------------
        city, region, country = self._parse_location(rec)

        # -- Links -----------------------------------------------------------
        linkedin, github, portfolio, other_links = self._parse_social_profiles(rec)

        # -- Headline --------------------------------------------------------
        headline = self._first_truthy(rec, [
            'job_title', 'title', 'headline', 'current_title',
        ])

        # -- Skills ----------------------------------------------------------
        skills = self._parse_skills(rec)

        # -- Experience ------------------------------------------------------
        experience = self._parse_work_history(rec)

        # -- Education -------------------------------------------------------
        education = self._parse_education_history(rec)

        # -- Years of experience (sometimes present as a top-level field) ----
        yoe = self._parse_years_experience(rec)

        return RawCandidate(
            source_id=self.SOURCE_ID,
            full_name=full_name,
            emails=emails,
            phones=phones,
            location_city=city,
            location_region=region,
            location_country=country,
            linkedin_url=linkedin,
            github_url=github,
            portfolio_url=portfolio,
            other_links=other_links,
            headline=headline,
            years_experience=yoe,
            skills=skills,
            experience=experience,
            education=education,
            raw_data=rec,
        )

    # -- Field-level helpers -------------------------------------------------

    @staticmethod
    def _first_truthy(rec: Dict[str, Any], keys: List[str]) -> Optional[str]:
        """Return the first non-empty string value among *keys*."""
        for key in keys:
            val = rec.get(key)
            if val and isinstance(val, str) and val.strip():
                return val.strip()
        return None

    @staticmethod
    def _to_string_list(rec: Dict[str, Any], keys: List[str]) -> List[str]:
        """Collect string(s) from multiple possible keys.

        Handles both scalar strings and lists of strings.
        """
        results: List[str] = []
        for key in keys:
            val = rec.get(key)
            if not val:
                continue
            if isinstance(val, str):
                results.append(val.strip())
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and item.strip():
                        results.append(item.strip())
        # Deduplicate while preserving order
        seen: set = set()
        deduped: List[str] = []
        for item in results:
            lower = item.lower()
            if lower not in seen:
                seen.add(lower)
                deduped.append(item)
        return deduped

    def _parse_location(self, rec: Dict[str, Any]) -> tuple[Optional[str], Optional[str], Optional[str]]:
        """Extract city, region, country from ATS location data.

        ATS systems store location in varied formats:
            * A single string: "San Francisco, CA, USA"
            * A nested object: {"city": "SF", "state": "CA", "country": "US"}
            * Separate top-level fields: "city", "state", "country"
        """
        # Try nested object first
        loc = rec.get('current_location') or rec.get('location') or {}

        if isinstance(loc, dict):
            return (
                self._clean(loc.get('city')),
                self._clean(loc.get('state') or loc.get('region')),
                self._clean(loc.get('country')),
            )

        if isinstance(loc, str) and loc.strip():
            return self._split_location_string(loc)

        # Fallback: top-level fields
        city = self._clean(rec.get('city'))
        region = self._clean(rec.get('state') or rec.get('region'))
        country = self._clean(rec.get('country'))
        if city or region or country:
            return city, region, country

        return None, None, None

    @staticmethod
    def _split_location_string(loc: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
        """Parse "City, Region, Country" into a 3-tuple.

        Heuristic: split by comma and assign positionally.
        """
        parts = [p.strip() for p in loc.split(',') if p.strip()]
        city = parts[0] if len(parts) >= 1 else None
        region = parts[1] if len(parts) >= 2 else None
        country = parts[2] if len(parts) >= 3 else None
        return city, region, country

    def _parse_social_profiles(
        self, rec: Dict[str, Any]
    ) -> tuple[Optional[str], Optional[str], Optional[str], List[str]]:
        """Extract social profile URLs.

        ATS exports may store these as:
            * A dict: {"linkedin": "...", "github": "..."}
            * A list of dicts: [{"type": "linkedin", "url": "..."}]
            * Separate top-level fields.
        """
        linkedin: Optional[str] = None
        github: Optional[str] = None
        portfolio: Optional[str] = None
        other: List[str] = []

        profiles = rec.get('social_profiles') or rec.get('links') or {}

        if isinstance(profiles, dict):
            linkedin = self._clean(profiles.get('linkedin'))
            github = self._clean(profiles.get('github'))
            portfolio = self._clean(profiles.get('portfolio') or profiles.get('website'))
            # Collect remaining URLs
            for key, url in profiles.items():
                if key not in ('linkedin', 'github', 'portfolio', 'website') and isinstance(url, str) and url.strip():
                    other.append(url.strip())

        elif isinstance(profiles, list):
            for entry in profiles:
                if not isinstance(entry, dict):
                    continue
                ptype = (entry.get('type') or entry.get('network') or '').lower()
                url = self._clean(entry.get('url') or entry.get('link'))
                if not url:
                    continue
                if 'linkedin' in ptype:
                    linkedin = url
                elif 'github' in ptype:
                    github = url
                elif ptype in ('portfolio', 'website', 'blog'):
                    portfolio = url
                else:
                    other.append(url)

        # Fallback to top-level fields
        if not linkedin:
            linkedin = self._clean(rec.get('linkedin_url') or rec.get('linkedin'))
        if not github:
            github = self._clean(rec.get('github_url') or rec.get('github'))
        if not portfolio:
            portfolio = self._clean(rec.get('portfolio_url') or rec.get('website'))

        return linkedin, github, portfolio, other

    @staticmethod
    def _parse_skills(rec: Dict[str, Any]) -> List[str]:
        """Extract skills list.

        Handles:
            * List of strings: ["Python", "SQL"]
            * Comma-separated string: "Python, SQL, Java"
            * List of dicts: [{"name": "Python", "level": "expert"}]
        """
        raw = rec.get('tech_skills') or rec.get('skills') or rec.get('technologies') or []

        if isinstance(raw, str):
            return [s.strip() for s in raw.split(',') if s.strip()]

        if isinstance(raw, list):
            skills: List[str] = []
            for item in raw:
                if isinstance(item, str) and item.strip():
                    skills.append(item.strip())
                elif isinstance(item, dict):
                    name = item.get('name') or item.get('skill') or ''
                    if isinstance(name, str) and name.strip():
                        skills.append(name.strip())
            return skills

        return []

    @staticmethod
    def _parse_work_history(rec: Dict[str, Any]) -> List[dict]:
        """Parse work_history into our intermediate experience dicts.

        ATS field mapping:
            employer / company     -> company
            role / title / position -> title
            start_date             -> start
            end_date               -> end
            description / summary  -> summary
        """
        history = rec.get('work_history') or rec.get('experience') or rec.get('positions') or []
        if not isinstance(history, list):
            return []

        entries: List[dict] = []
        for item in history:
            if not isinstance(item, dict):
                continue
            company = item.get('employer') or item.get('company') or item.get('organization') or ''
            title = item.get('role') or item.get('title') or item.get('position') or ''
            start = item.get('start_date') or item.get('start') or ''
            end = item.get('end_date') or item.get('end') or ''
            summary = item.get('description') or item.get('summary') or ''

            # Only include entries that have at least a company or title
            if (company and str(company).strip()) or (title and str(title).strip()):
                entries.append({
                    'company': str(company).strip(),
                    'title': str(title).strip(),
                    'start': str(start).strip() if start else None,
                    'end': str(end).strip() if end else None,
                    'summary': str(summary).strip() if summary else None,
                })
        return entries

    @staticmethod
    def _parse_education_history(rec: Dict[str, Any]) -> List[dict]:
        """Parse education_history into our intermediate education dicts.

        ATS field mapping:
            school / institution   -> institution
            degree_type / degree   -> degree
            major / field          -> field
            graduation_year / year -> end_year
        """
        history = rec.get('education_history') or rec.get('education') or []
        if not isinstance(history, list):
            return []

        entries: List[dict] = []
        for item in history:
            if not isinstance(item, dict):
                continue
            institution = item.get('school') or item.get('institution') or item.get('university') or ''
            degree = item.get('degree_type') or item.get('degree') or ''
            major = item.get('major') or item.get('field') or item.get('field_of_study') or ''
            year_raw = item.get('graduation_year') or item.get('end_year') or item.get('year')

            # Parse year to int
            end_year: Optional[int] = None
            if year_raw is not None:
                try:
                    end_year = int(year_raw)
                except (ValueError, TypeError):
                    pass

            if institution and str(institution).strip():
                entries.append({
                    'institution': str(institution).strip(),
                    'degree': str(degree).strip() if degree else None,
                    'field': str(major).strip() if major else None,
                    'end_year': end_year,
                })
        return entries

    @staticmethod
    def _parse_years_experience(rec: Dict[str, Any]) -> Optional[float]:
        """Extract years-of-experience from various possible fields."""
        for key in ('years_experience', 'yoe', 'experience_years', 'total_experience'):
            val = rec.get(key)
            if val is None:
                continue
            try:
                return float(val)
            except (ValueError, TypeError):
                continue
        return None

    @staticmethod
    def _clean(val: Any) -> Optional[str]:
        """Return stripped string or None."""
        if val and isinstance(val, str) and val.strip():
            return val.strip()
        return None


# Alias for test compatibility
AtsJsonExtractor = ATSJSONExtractor

