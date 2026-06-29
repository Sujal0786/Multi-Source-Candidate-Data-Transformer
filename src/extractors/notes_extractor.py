"""
Notes Extractor - mines structured data from free-text recruiter notes.

Why regex-based extraction?
    Recruiter notes are inherently unstructured, but follow *semi-consistent*
    patterns:  "Candidate: Jane Smith", "Skills: Python, SQL", "5+ years".
    Full NLP/NER would be overkill for a data-engineering pipeline and adds a
    heavy dependency.  Regex gives us 80/20 accuracy with zero external deps.

Note Segmentation:
    A single .txt file may describe multiple candidates.  We split on blank
    lines (2+ consecutive newlines) or horizontal rules ('---', '===', '***').
    Each segment is treated as a separate candidate.

Extraction Strategy per Field:
    * **Name**:     "Candidate:", "Name:", or first capitalized multi-word line.
    * **Email**:    RFC-5322-lite regex (covers 99 % of real addresses).
    * **Phone**:    Multiple formats - +1-xxx-xxx-xxxx, (xxx) xxx-xxxx, etc.
    * **Skills**:   Lines starting with "Skills:", "Technologies:", "Tech stack:".
    * **Company**:  "Company:", "Works at", "Currently at", "@ Acme".
    * **YoE**:      "X years", "X+ years", "X yrs" of experience.
    * **Education**: "BS/MS/PhD in ...", university name heuristics.

All regexes are compiled once at module load for performance.
"""

import logging
import re
from pathlib import Path
from typing import Dict, List, Optional

from src.extractors.base import BaseExtractor
from src.models import RawCandidate

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Compiled regex patterns
# ---------------------------------------------------------------------------
# We compile at module level (not inside methods) to avoid re-compilation on
# every call.  The ``re.IGNORECASE`` flag is used throughout because recruiter
# notes have inconsistent casing.

# Segment separator: 2+ blank lines, or a line of dashes/equals/asterisks
_SEGMENT_SPLITTER = re.compile(
    r'(?:\n\s*\n\s*\n)|'        # 2+ consecutive blank lines
    r'(?:^[ \t]*[-=*]{3,}[ \t]*$)',  # horizontal rule: ---, ===, ***
    re.MULTILINE,
)

# -- Name patterns ----------------------------------------------------------
# "Candidate: Jane Smith"  or  "Name: John Doe"
_NAME_LABELED = re.compile(
    r'(?:candidate|name|applicant)\s*[:\-]\s*(.+)',
    re.IGNORECASE,
)
# Fallback: first line that looks like a proper name (2-4 capitalized words)
_NAME_HEURISTIC = re.compile(
    r'^([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3})\s*$',
    re.MULTILINE,
)

# -- Email -------------------------------------------------------------------
_EMAIL = re.compile(
    r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}',
)

# -- Phone -------------------------------------------------------------------
# Matches: +1-234-567-8901, (234) 567-8901, 234.567.8901, +44 20 7946 0958
_PHONE = re.compile(
    r'(?:\+?\d{1,3}[\s\-.]?)?'          # optional country code
    r'(?:\(?\d{2,4}\)?[\s\-.]?)'         # area code
    r'\d{3,4}[\s\-.]?'                   # first group
    r'\d{3,4}',                          # second group
)

# -- Skills ------------------------------------------------------------------
# "Skills: Python, SQL, Java" or "Technologies: ..." or "Tech stack: ..."
_SKILLS_LABELED = re.compile(
    r'(?:skills|technologies|tech\s*stack|technical\s*skills|proficient\s*in|expertise)\s*[:\- ]\s*(.+)',
    re.IGNORECASE,
)

# -- Company -----------------------------------------------------------------
# "Company: Google" or "Works at Google" or "Currently at Google" or "@ Google"
_COMPANY = re.compile(
    r'(?:'
    r'(?:company|employer|current\s*company|org(?:anization)?)\s*[:\- ]\s*(.+)'
    r'|'
    r'(?:works?\s+at|working\s+at|currently\s+at|employed\s+at|joined)\s+(.+)'
    r'|'
    r'@\s*(\S+(?:\s+\S+)?)'
    r')',
    re.IGNORECASE,
)

# -- Title / Role -----------------------------------------------------------
_TITLE = re.compile(
    r'(?:title|role|position|designation)\s*[:\- ]\s*(.+)',
    re.IGNORECASE,
)

# -- Years of experience ----------------------------------------------------
# "5 years", "5+ years", "5.5 yrs", "10+ years of experience"
_YOE = re.compile(
    r'(\d+\.?\d*)\s*\+?\s*(?:years?|yrs?)(?:\s+(?:of\s+)?(?:experience|exp))?',
    re.IGNORECASE,
)

# -- Education ---------------------------------------------------------------
# "BS in Computer Science", "Master's in AI", "PhD Physics"
_DEGREE = re.compile(
    r"(?:B\.?S\.?|B\.?A\.?|B\.?Tech|Bachelor(?:'?s)?|"
    r"M\.?S\.?|M\.?A\.?|M\.?Tech|Master(?:'?s)?|MBA|"
    r"Ph\.?D\.?|Doctorate)\s*"
    r"(?:in\s+|of\s+|,\s*)?"
    r"([A-Za-z\s&]+)?",
    re.IGNORECASE,
)
# University / institute heuristic
_UNIVERSITY = re.compile(
    r'(?:University|Institute|College|School|Academy)\s+(?:of\s+)?[A-Z][A-Za-z\s,]+',
    re.IGNORECASE,
)

# -- LinkedIn ----------------------------------------------------------------
_LINKEDIN = re.compile(
    r'(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9_\-]+/?',
    re.IGNORECASE,
)

# -- GitHub URL in notes -----------------------------------------------------
_GITHUB_URL = re.compile(
    r'(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9_\-]+/?',
    re.IGNORECASE,
)


class NotesExtractor(BaseExtractor):
    """Extracts candidate data from free-text recruiter notes.

    Each text block (separated by blank lines or '---') is treated as a
    separate candidate.  Regex patterns mine structured fields from the
    unstructured text.

    Usage:
        extractor = NotesExtractor()
        candidates = extractor.safe_extract('recruiter_notes.txt')
    """

    SOURCE_ID: str = 'recruiter_notes'

    def extract(self, source_path: str) -> List[RawCandidate]:
        """Parse a .txt file of recruiter notes into ``RawCandidate`` objects.

        Args:
            source_path: Path to the notes file.

        Returns:
            List of ``RawCandidate`` - one per note block.
        """
        path = Path(source_path)
        if not path.exists():
            logger.warning('[%s] File not found: %s', self.SOURCE_ID, source_path)
            return []

        text = self._read_file(path)
        if not text or not text.strip():
            logger.warning('[%s] File is empty: %s', self.SOURCE_ID, source_path)
            return []

        segments = self._split_into_segments(text)
        logger.debug('[%s] Found %d note segment(s)', self.SOURCE_ID, len(segments))

        candidates: List[RawCandidate] = []
        for segment in segments:
            candidate = self._parse_segment(segment)
            if candidate is not None:
                candidates.append(candidate)

        return candidates

    # -- File I/O ------------------------------------------------------------

    @staticmethod
    def _read_file(path: Path) -> Optional[str]:
        """Read text file with encoding fallback."""
        for encoding in ('utf-8', 'utf-8-sig', 'latin-1'):
            try:
                return path.read_text(encoding=encoding)
            except (UnicodeDecodeError, ValueError):
                continue
        logger.warning('Could not decode file: %s', path)
        return None

    # -- Segmentation --------------------------------------------------------

    @staticmethod
    def _split_into_segments(text: str) -> List[str]:
        """Split notes into candidate-sized blocks.

        Split points:
            * Two or more consecutive blank lines.
            * Horizontal rule lines (---, ===, ***).

        We discard empty segments.
        """
        segments = _SEGMENT_SPLITTER.split(text)
        return [s.strip() for s in segments if s and s.strip()]

    # -- Per-segment parsing -------------------------------------------------

    def _parse_segment(self, segment: str) -> Optional[RawCandidate]:
        """Extract all available fields from a single note block.

        Returns None if the segment is too short or yields no usable data
        (e.g., a stray horizontal rule or blank noise).
        """
        # Minimum viable content - skip segments shorter than 10 chars
        if len(segment) < 10:
            return None

        name = self._extract_name(segment)
        emails = self._extract_emails(segment)
        phones = self._extract_phones(segment)
        skills = self._extract_skills(segment)
        company, title = self._extract_company_and_title(segment)
        yoe = self._extract_yoe(segment)
        education = self._extract_education(segment)
        linkedin = self._extract_linkedin(segment)
        github_url = self._extract_github_url(segment)

        # If we couldn't extract anything useful, skip this segment
        has_data = any([
            name, emails, phones, skills, company, title, yoe, education,
            linkedin, github_url,
        ])
        if not has_data:
            logger.debug('[%s] Segment yielded no data, skipping', self.SOURCE_ID)
            return None

        # Build experience entry from company + title
        experience: List[dict] = []
        if company or title:
            experience.append({
                'company': company or '',
                'title': title or '',
            })

        return RawCandidate(
            source_id=self.SOURCE_ID,
            full_name=name,
            emails=emails,
            phones=phones,
            linkedin_url=linkedin,
            github_url=github_url,
            headline=title,
            years_experience=yoe,
            skills=skills,
            experience=experience,
            education=education,
            raw_data={'raw_text': segment},
        )

    # -- Individual field extractors -----------------------------------------

    @staticmethod
    def _extract_name(text: str) -> Optional[str]:
        """Extract candidate name.

        Priority:
            1. Labeled pattern: "Candidate: Jane Smith"
            2. Heuristic: first line that looks like a proper name.

        Why not just take the first line?
            Notes often start with dates, tags, or headers - we need the
            heuristic to skip those.
        """
        # Try labeled pattern first
        match = _NAME_LABELED.search(text)
        if match:
            name = match.group(1).strip().rstrip('.')
            # Sanity check: names shouldn't be overly long
            if name and len(name) < 60:
                return name

        # Heuristic: look at first ~5 lines for a name-like pattern
        for line in text.splitlines()[:5]:
            match = _NAME_HEURISTIC.match(line.strip())
            if match:
                return match.group(1).strip()

        return None

    @staticmethod
    def _extract_emails(text: str) -> List[str]:
        """Extract all email addresses from the text.

        Deduplicates case-insensitively while preserving original casing.
        """
        raw_matches = _EMAIL.findall(text)
        seen: set = set()
        emails: List[str] = []
        for email in raw_matches:
            lower = email.lower()
            if lower not in seen:
                seen.add(lower)
                emails.append(email)
        return emails

    @staticmethod
    def _extract_phones(text: str) -> List[str]:
        """Extract phone numbers from the text.

        The regex is intentionally broad - it may over-match on things
        like ZIP codes.  We filter by requiring at least 7 digits total
        (shortest valid phone number).
        """
        raw_matches = _PHONE.findall(text)
        phones: List[str] = []
        seen: set = set()
        for phone in raw_matches:
            digits = re.sub(r'\D', '', phone)
            # Filter: need at least 7 digits for a valid phone number
            if len(digits) >= 7 and digits not in seen:
                seen.add(digits)
                phones.append(phone.strip())
        return phones

    @staticmethod
    def _extract_skills(text: str) -> List[str]:
        """Extract skills from labeled lines.

        Handles comma-separated, slash-separated, and pipe-separated lists.
        Example: "Skills: Python, SQL, Java/Kotlin | React"
        """
        skills: List[str] = []
        seen: set = set()

        for match in _SKILLS_LABELED.finditer(text):
            raw_list = match.group(1)
            # Split on commas, slashes, pipes, and semicolons
            items = re.split(r'[,/|;]', raw_list)
            for item in items:
                skill = item.strip().rstrip('.')
                if skill and skill.lower() not in seen and len(skill) < 50:
                    seen.add(skill.lower())
                    skills.append(skill)

        return skills

    @staticmethod
    def _extract_company_and_title(text: str) -> tuple[Optional[str], Optional[str]]:
        """Extract current company and job title.

        Returns:
            (company, title) - either or both may be None.
        """
        company: Optional[str] = None
        title: Optional[str] = None

        # Company
        match = _COMPANY.search(text)
        if match:
            # The regex has 3 capture groups (one per alternative)
            raw = match.group(1) or match.group(2) or match.group(3)
            if raw:
                company = raw.strip().rstrip('.')

        # Title
        match = _TITLE.search(text)
        if match:
            title = match.group(1).strip().rstrip('.')

        return company, title

    @staticmethod
    def _extract_yoe(text: str) -> Optional[float]:
        """Extract years of experience.

        Takes the *first* match, which is usually the most prominent mention.
        """
        match = _YOE.search(text)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                return None
        return None

    @staticmethod
    def _extract_education(text: str) -> List[dict]:
        """Extract education entries.

        Strategy:
            1. Look for degree patterns (BS, MS, PhD, etc.) and capture
               the field of study.
            2. Look for university/institute names.
            3. Combine: if a degree and university are found in the same
               segment, pair them.  Otherwise, create separate entries.
        """
        entries: List[dict] = []

        # Find degree mentions
        degree_matches = list(_DEGREE.finditer(text))
        # Find university mentions
        uni_matches = list(_UNIVERSITY.finditer(text))

        if degree_matches:
            for dm in degree_matches:
                degree_text = dm.group(0).strip()
                field_text = dm.group(1).strip() if dm.group(1) else None

                # Extract just the degree abbreviation
                degree_abbrev = degree_text.split()[0] if degree_text else None
                # Clean trailing "in" or "of" from field
                if field_text:
                    field_text = field_text.strip().rstrip('.')
                    if not field_text:
                        field_text = None

                entry: Dict[str, Optional[str | int]] = {
                    'institution': None,
                    'degree': degree_abbrev,
                    'field': field_text,
                    'end_year': None,
                }

                # Try to find a nearby university name
                for um in uni_matches:
                    entry['institution'] = um.group(0).strip()
                    break  # use the first one found

                # Only add if we have at least degree info
                if entry.get('degree'):
                    entries.append(entry)

        elif uni_matches:
            # No degree patterns found, but university names exist
            for um in uni_matches:
                entries.append({
                    'institution': um.group(0).strip(),
                    'degree': None,
                    'field': None,
                    'end_year': None,
                })

        return entries

    @staticmethod
    def _extract_linkedin(text: str) -> Optional[str]:
        """Extract a LinkedIn profile URL."""
        match = _LINKEDIN.search(text)
        if match:
            url = match.group(0)
            # Ensure https:// prefix
            if not url.startswith('http'):
                url = f'https://{url}'
            return url
        return None

    @staticmethod
    def _extract_github_url(text: str) -> Optional[str]:
        """Extract a GitHub profile URL."""
        match = _GITHUB_URL.search(text)
        if match:
            url = match.group(0)
            if not url.startswith('http'):
                url = f'https://{url}'
            return url
        return None
