"""
CSV Extractor - parses recruiter-exported spreadsheets.

Why CSV needs special handling:
    Recruiter CSVs are notoriously inconsistent.  Common problems include:
    * BOM characters (\\ufeff) prepended by Excel on Windows.
    * Semicolon delimiters (common in European locales).
    * Missing or reordered columns.
    * Empty rows, trailing whitespace, and inconsistent quoting.
    * Mixed encodings (UTF-8 vs. latin-1).

    This extractor defends against all of the above by sniffing the delimiter,
    stripping BOM, normalizing column names, and skipping rows that are
    entirely empty.

Column Mapping:
    We accept a generous set of column aliases (e.g., "Email", "email",
    "contact_email") and map them to RawCandidate fields.  Unrecognised
    columns are silently ignored but preserved in ``raw_data``.
"""

import csv
import io
import logging
from pathlib import Path
from typing import Dict, List, Optional

from src.extractors.base import BaseExtractor
from src.models import RawCandidate

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Column-alias lookup tables
# ---------------------------------------------------------------------------
# Each key is a canonical field; the value is a set of possible CSV header
# names (lowercased, stripped).  This approach is more maintainable than a
# giant if/elif chain and is easy to extend.

_COLUMN_ALIASES: Dict[str, set] = {
    'name': {
        'name', 'full_name', 'fullname', 'candidate_name', 'candidate',
        'applicant_name', 'applicant', 'first_last',
    },
    'email': {
        'email', 'e-mail', 'email_address', 'contact_email', 'mail',
        'candidate_email',
    },
    'phone': {
        'phone', 'phone_number', 'contact_phone', 'telephone', 'mobile',
        'cell', 'tel',
    },
    'company': {
        'company', 'current_company', 'employer', 'organization',
        'organisation', 'current_employer',
    },
    'title': {
        'title', 'job_title', 'position', 'role', 'current_title',
        'current_role', 'headline',
    },
    'location': {
        'location', 'city', 'current_location', 'address', 'region',
    },
    'linkedin': {
        'linkedin', 'linkedin_url', 'linkedin_profile',
    },
    'skills': {
        'skills', 'tech_skills', 'technologies', 'tech_stack',
    },
    'experience_years': {
        'years_experience', 'experience_years', 'yoe', 'years_of_experience',
        'experience',
    },
}


def _resolve_column(header: str) -> Optional[str]:
    """Map a raw CSV header to a canonical field name, or None."""
    normalized = header.strip().lower().replace(' ', '_')
    for canonical, aliases in _COLUMN_ALIASES.items():
        if normalized in aliases:
            return canonical
    return None


def _strip_bom(text: str) -> str:
    """Remove UTF-8 BOM if present.

    Excel on Windows prepends \\ufeff to UTF-8 CSVs.  If we don't strip it
    the first column header becomes invisible garbage.
    """
    return text.lstrip('\ufeff')


def _detect_delimiter(sample: str) -> str:
    """Sniff the delimiter by counting occurrences in the first few lines.

    Falls back to comma.  We only check comma and semicolon because those
    cover >99 % of recruiter CSVs in practice.
    """
    comma_count = sample.count(',')
    semicolon_count = sample.count(';')
    # Semicolons must significantly outnumber commas to win - commas may
    # legitimately appear inside quoted fields.
    return ';' if semicolon_count > comma_count else ','


def _parse_experience_years(raw: str) -> Optional[float]:
    """Best-effort parse of an experience-years value.

    Handles: '5', '5.5', '5+', '5 years', '' (returns None).
    """
    if not raw:
        return None
    cleaned = raw.strip().lower().replace('+', '').replace('years', '').replace('yrs', '').strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


class CSVExtractor(BaseExtractor):
    """Extracts candidate data from recruiter CSV exports.

    Usage:
        extractor = CSVExtractor()
        candidates = extractor.safe_extract('recruiter_data.csv')
    """

    SOURCE_ID: str = 'recruiter_csv'

    def extract(self, source_path: str) -> List[RawCandidate]:
        """Parse a CSV file into a list of ``RawCandidate`` objects.

        Steps:
            1. Read the file, stripping BOM and detecting encoding.
            2. Sniff the delimiter (comma vs. semicolon).
            3. Map column headers to canonical field names.
            4. Iterate rows, skip empty ones, build RawCandidate per row.

        Args:
            source_path: Path to the CSV file.

        Returns:
            List of ``RawCandidate`` objects - one per non-empty row.
        """
        path = Path(source_path)
        if not path.exists():
            logger.warning('[%s] File not found: %s', self.SOURCE_ID, source_path)
            return []

        # -- Read with encoding fallback ------------------------------------
        raw_text = self._read_file(path)
        if raw_text is None:
            return []

        raw_text = _strip_bom(raw_text)
        if not raw_text.strip():
            logger.warning('[%s] File is empty: %s', self.SOURCE_ID, source_path)
            return []

        # -- Delimiter detection on the first 5 lines ----------------------
        sample = '\n'.join(raw_text.splitlines()[:5])
        delimiter = _detect_delimiter(sample)
        logger.debug('[%s] Detected delimiter: %r', self.SOURCE_ID, delimiter)

        # -- Parse CSV ------------------------------------------------------
        reader = csv.DictReader(io.StringIO(raw_text), delimiter=delimiter)
        if reader.fieldnames is None:
            logger.warning('[%s] No headers found in %s', self.SOURCE_ID, source_path)
            return []

        # Build a mapping: csv_column_name -> canonical_field_name
        col_map: Dict[str, Optional[str]] = {}
        for col in reader.fieldnames:
            col_map[col] = _resolve_column(col)

        candidates: List[RawCandidate] = []
        for row_num, row in enumerate(reader, start=2):  # row 1 = header
            candidate = self._row_to_candidate(row, col_map, row_num)
            if candidate is not None:
                candidates.append(candidate)

        return candidates

    # -- Private helpers ----------------------------------------------------

    @staticmethod
    def _read_file(path: Path) -> Optional[str]:
        """Read file content, trying UTF-8 first, then latin-1 fallback.

        Why latin-1 fallback?
            Some legacy HR systems export in Windows-1252 / latin-1.
            latin-1 never raises a decode error (every byte is valid), so it
            acts as a safe last resort.
        """
        for encoding in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                return path.read_text(encoding=encoding)
            except (UnicodeDecodeError, ValueError):
                continue
        logger.warning('Could not decode file: %s', path)
        return None

    def _row_to_candidate(
        self,
        row: Dict[str, str],
        col_map: Dict[str, Optional[str]],
        row_num: int,
    ) -> Optional[RawCandidate]:
        """Convert a single CSV row dict into a RawCandidate.

        Returns None for rows that are entirely empty or whitespace.
        """
        # Skip fully-empty rows (common trailing rows in Excel exports)
        if all(not (v or '').strip() for v in row.values()):
            return None

        # Reverse-map: canonical_field -> value
        fields: Dict[str, str] = {}
        for col_name, value in row.items():
            canonical = col_map.get(col_name)
            if canonical and value:
                fields[canonical] = value.strip()

        # Short-circuit: if there's literally no usable data, skip
        if not fields:
            logger.debug('[%s] Row %d has no recognized fields, skipping', self.SOURCE_ID, row_num)
            return None

        # Build skills list from comma-separated string
        skills: List[str] = []
        if 'skills' in fields:
            skills = [s.strip() for s in fields['skills'].split(',') if s.strip()]

        # Build experience entry if company or title is present
        experience: List[dict] = []
        if fields.get('company') or fields.get('title'):
            experience.append({
                'company': fields.get('company', ''),
                'title': fields.get('title', ''),
            })

        # Parse location - CSV usually has a single "location" column
        city: Optional[str] = None
        region: Optional[str] = None
        if 'location' in fields:
            city, region = self._parse_location(fields['location'])

        candidate = RawCandidate(
            source_id=self.SOURCE_ID,
            full_name=fields.get('name'),
            emails=[fields['email']] if fields.get('email') else [],
            phones=[fields['phone']] if fields.get('phone') else [],
            location_city=city,
            location_region=region,
            linkedin_url=fields.get('linkedin'),
            headline=fields.get('title'),
            years_experience=_parse_experience_years(fields.get('experience_years', '')),
            skills=skills,
            experience=experience,
            raw_data={k: v for k, v in row.items() if v},  # preserve original
        )
        return candidate

    @staticmethod
    def _parse_location(location_str: str) -> tuple[Optional[str], Optional[str]]:
        """Best-effort split of a location string into (city, region).

        Common formats:
            'San Francisco, CA'  ->  ('San Francisco', 'CA')
            'New York'           ->  ('New York', None)
            'London, UK'         ->  ('London', 'UK')
        """
        if ',' in location_str:
            parts = [p.strip() for p in location_str.split(',', 1)]
            return parts[0] or None, parts[1] or None
        return location_str.strip() or None, None


# Alias for test compatibility
CsvExtractor = CSVExtractor

