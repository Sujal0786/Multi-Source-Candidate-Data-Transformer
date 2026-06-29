"""
Pipeline Orchestrator - the 7-stage candidate data transformation engine.

This module wires together all the components into a coherent pipeline:

    Stage 1: Detect & load source files from input directory
    Stage 2: Extract raw candidates from each source
    Stage 3: Normalize all raw candidate fields
    Stage 4: Match & merge into canonical profiles
    Stage 5: Score confidence
    Stage 6: Project to output config
    Stage 7: Validate & emit

Why a pipeline class instead of a simple function?
    1. Configuration: The pipeline holds output config, logging settings, etc.
    2. Extensibility: Each stage can be overridden in a subclass.
    3. Observability: Stage timing is logged for performance debugging.
    4. Error isolation: Each stage catches and reports errors independently.

Performance note:
    For the expected scale (tens to hundreds of candidates), this
    single-threaded pipeline is more than fast enough. At 10K+ candidates,
    the merger's pairwise fuzzy matching would become the bottleneck,
    and we'd want to add blocking/bucketing before comparison.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from src.confidence import score_profile
from src.merger import match_and_merge
from src.models import CanonicalProfile, RawCandidate
from src.normalizers.date import normalize_date
from src.normalizers.location import normalize_location, normalize_location_fields
from src.normalizers.phone import normalize_phone
from src.normalizers.skills import normalize_skills
from src.projector import DEFAULT_CONFIG, project_many
from src.validator import ValidationResult, validate_many

logger = logging.getLogger(__name__)


# --- Source file detection ---
# Maps file patterns to source types. The order matters: first match wins.
_SOURCE_PATTERNS: dict[str, str] = {
    "ats": "ats_json",
    "recruiter_notes": "recruiter_notes",
    "github": "github_api",
    "recruiter": "recruiter_csv",
}


def _detect_source_type(filepath: Path) -> str:
    """Detect source type from filename conventions.

    We use filename patterns rather than content inspection because:
    1. It's faster (no parsing needed)
    2. It's deterministic (same file always -> same type)
    3. It matches real-world conventions (ATS exports are named 'ats_*.json')

    Falls back to extension-based detection if no pattern matches.
    """
    name_lower = filepath.stem.lower()

    for pattern, source_type in _SOURCE_PATTERNS.items():
        if pattern in name_lower:
            return source_type

    # Extension-based fallback
    ext = filepath.suffix.lower()
    if ext == ".json":
        return "ats_json"
    elif ext == ".csv":
        return "recruiter_csv"
    elif ext == ".txt" or ext == ".md":
        return "recruiter_notes"

    return "unknown"


def _load_json_source(filepath: Path) -> list[dict[str, Any]]:
    """Load a JSON source file, handling both single-object and array formats."""
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)

        if isinstance(data, list):
            return data
        elif isinstance(data, dict):
            # Could be a single candidate or a wrapper with a 'candidates' key
            if "candidates" in data:
                return data["candidates"]
            return [data]
        else:
            logger.warning("Unexpected JSON structure in %s", filepath)
            return []
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.error("Failed to parse JSON from %s: %s", filepath, exc)
        return []


def _load_csv_source(filepath: Path) -> list[dict[str, Any]]:
    """Load a CSV source file into a list of dicts."""
    import csv

    try:
        with open(filepath, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            return [dict(row) for row in reader]
    except Exception as exc:
        logger.error("Failed to parse CSV from %s: %s", filepath, exc)
        return []


def _load_text_source(filepath: Path) -> list[dict[str, Any]]:
    """Load a text/markdown source file as a single record."""
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
        return [{"raw_text": content, "source_file": str(filepath)}]
    except Exception as exc:
        logger.error("Failed to read text from %s: %s", filepath, exc)
        return []


class CandidateTransformerPipeline:
    """Orchestrates the full 7-stage candidate data transformation.

    Usage:
        pipeline = CandidateTransformerPipeline(output_config=my_config)
        results = pipeline.run('data/input/', 'data/output/merged.json')

    The pipeline is designed to be robust: individual stage failures are
    caught and logged, and the pipeline continues with whatever data it can.
    This "best effort" approach is critical in production - a malformed
    record in one source shouldn't crash the entire batch.
    """

    def __init__(self, output_config: dict[str, Any] | None = None) -> None:
        """Initialize the pipeline.

        Args:
            output_config: Optional projector configuration. If None,
                uses DEFAULT_CONFIG which includes all fields.
        """
        self.output_config = output_config or DEFAULT_CONFIG
        self._stage_timings: dict[str, float] = {}

    def run(
        self,
        input_dir: str,
        output_path: str | None = None,
    ) -> list[dict[str, Any]]:
        """Execute the full 7-stage pipeline.

        Args:
            input_dir: Directory containing source files.
            output_path: Optional path to write JSON output. If None,
                results are returned but not written.

        Returns:
            List of projected, validated candidate dicts.
        """
        pipeline_start = time.time()
        logger.info("=" * 60)
        logger.info("PIPELINE START - input_dir=%s", input_dir)
        logger.info("=" * 60)

        # Stage 1: Detect & Load
        source_records = self._stage_1_load(input_dir)
        if not source_records:
            logger.warning("No source data found in %s - pipeline exiting", input_dir)
            return []

        # Stage 2: Extract raw candidates
        raw_candidates = self._stage_2_extract(source_records)
        if not raw_candidates:
            logger.warning("No candidates extracted - pipeline exiting")
            return []

        # Stage 3: Normalize
        normalized = self._stage_3_normalize(raw_candidates)

        # Stage 4: Match & Merge
        profiles = self._stage_4_merge(normalized)
        if not profiles:
            logger.warning("No profiles after merging - pipeline exiting")
            return []

        # Stage 5: Score confidence
        scored_profiles = self._stage_5_score(profiles)

        # Stage 6: Project
        projected = self._stage_6_project(scored_profiles)

        # Stage 7: Validate & Emit
        results = self._stage_7_validate(projected, output_path)

        pipeline_elapsed = time.time() - pipeline_start
        logger.info("=" * 60)
        logger.info(
            "PIPELINE COMPLETE - %d profiles in %.2fs",
            len(results), pipeline_elapsed,
        )
        logger.info("Stage timings: %s", self._stage_timings)
        logger.info("=" * 60)

        return results

    def _timed_stage(self, stage_name: str) -> float:
        """Record the start time for a stage. Returns start time."""
        start = time.time()
        logger.info("--- Stage: %s ---", stage_name)
        return start

    def _end_stage(self, stage_name: str, start: float, count: int) -> None:
        """Log stage completion with timing."""
        elapsed = time.time() - start
        self._stage_timings[stage_name] = round(elapsed, 3)
        logger.info(
            "    ok %s complete: %d items in %.3fs",
            stage_name, count, elapsed,
        )

    # -----------------------------------------------------------------
    # Stage 1: Detect & Load Sources
    # -----------------------------------------------------------------

    def _stage_1_load(
        self, input_dir: str
    ) -> list[tuple[str, str, list[dict[str, Any]]]]:
        """Detect source files and load their raw data.

        Returns list of (source_type, filepath, records) tuples.
        """
        start = self._timed_stage("1_detect_load")

        input_path = Path(input_dir)
        if not input_path.exists():
            logger.error("Input directory does not exist: %s", input_dir)
            return []

        source_records: list[tuple[str, str, list[dict[str, Any]]]] = []

        # Scan for supported file types
        supported_extensions = {".json", ".csv", ".txt", ".md"}
        for filepath in sorted(input_path.iterdir()):
            if filepath.is_file() and filepath.suffix.lower() in supported_extensions:
                source_type = _detect_source_type(filepath)
                logger.info("    Found: %s -> type=%s", filepath.name, source_type)

                # Load based on extension
                ext = filepath.suffix.lower()
                if ext == ".json":
                    records = _load_json_source(filepath)
                elif ext == ".csv":
                    records = _load_csv_source(filepath)
                else:
                    records = _load_text_source(filepath)

                if records:
                    source_records.append((source_type, str(filepath), records))

        self._end_stage("1_detect_load", start, len(source_records))
        return source_records

    # -----------------------------------------------------------------
    # Stage 2: Extract Raw Candidates
    # -----------------------------------------------------------------

    def _stage_2_extract(
        self, source_records: list[tuple[str, str, list[dict[str, Any]]]]
    ) -> list[RawCandidate]:
        """Convert raw source files into RawCandidate objects using dedicated extractors.

        Each source type (ATS, CSV, GitHub, Notes) has its own complex mapping
        and parsing logic isolated in its own extractor class.
        """
        start = self._timed_stage("2_extract")
        candidates: list[RawCandidate] = []

        from src.extractors.csv_extractor import CSVExtractor
        from src.extractors.ats_json_extractor import ATSJSONExtractor
        from src.extractors.github_extractor import GitHubExtractor
        from src.extractors.notes_extractor import NotesExtractor

        extractors = {
            "recruiter_csv": CSVExtractor(),
            "ats_json": ATSJSONExtractor(),
            "github_api": GitHubExtractor(),
            "recruiter_notes": NotesExtractor(),
        }

        # Deduplicate file paths to avoid double extracting if a file was loaded twice
        seen_files = set()
        for source_type, filepath, _ in source_records:
            if filepath in seen_files:
                continue
            seen_files.add(filepath)

            extractor = extractors.get(source_type)
            if extractor:
                try:
                    extracted = extractor.safe_extract(filepath)
                    candidates.extend(extracted)
                except Exception as exc:
                    logger.error(
                        "Extractor %s failed for %s: %s",
                        source_type, filepath, exc, exc_info=True,
                    )
            else:
                logger.warning("No extractor found for source type: %s", source_type)

        self._end_stage("2_extract", start, len(candidates))
        return candidates

    def _extract_candidate(
        self, source_type: str, filepath: str, record: dict[str, Any]
    ) -> RawCandidate | None:
        """Extract a single RawCandidate from a source record.

        Handles the field mapping differences between source types:
        - ATS JSON: structured with nested objects
        - Recruiter CSV: flat key-value pairs
        - GitHub API: specific GitHub-oriented fields
        - Recruiter Notes: mostly free text

        Args:
            source_type: The detected source type.
            filepath: Path to the source file (for provenance).
            record: The raw data dict from the source.

        Returns:
            A RawCandidate, or None if the record has no useful data.
        """
        # Common field extraction with fallbacks
        name = (
            record.get("full_name")
            or record.get("name")
            or record.get("candidate_name")
            or record.get("Name")
        )

        # Email extraction - handle string or list
        emails_raw = record.get("emails") or record.get("email") or record.get("Email") or []
        if isinstance(emails_raw, str):
            emails_raw = [e.strip() for e in emails_raw.split(",") if e.strip()]
        elif not isinstance(emails_raw, list):
            emails_raw = []

        # Phone extraction - handle string or list
        phones_raw = record.get("phones") or record.get("phone") or record.get("Phone") or []
        if isinstance(phones_raw, str):
            phones_raw = [phones_raw]
        elif not isinstance(phones_raw, list):
            phones_raw = []

        # Location - handle string or dict
        location_raw = record.get("location") or record.get("Location") or ""
        city, region, country = None, None, None
        if isinstance(location_raw, dict):
            city = location_raw.get("city")
            region = location_raw.get("region") or location_raw.get("state")
            country = location_raw.get("country")
        elif isinstance(location_raw, str):
            # Will be parsed by normalizer later
            from src.normalizers.location import normalize_location as _nl
            loc = _nl(location_raw)
            city, region, country = loc.get("city"), loc.get("region"), loc.get("country")

        # Skills - handle string or list
        skills_raw = record.get("skills") or record.get("Skills") or []
        if isinstance(skills_raw, str):
            skills_raw = [s.strip() for s in skills_raw.split(",") if s.strip()]
        elif not isinstance(skills_raw, list):
            skills_raw = []

        # Links
        linkedin = record.get("linkedin_url") or record.get("linkedin") or record.get("LinkedIn")
        github = record.get("github_url") or record.get("github") or record.get("GitHub")
        portfolio = record.get("portfolio_url") or record.get("portfolio") or record.get("website")

        # Experience
        experience = record.get("experience") or record.get("work_experience") or []
        if not isinstance(experience, list):
            experience = []

        # Education
        education = record.get("education") or []
        if not isinstance(education, list):
            education = []

        # Years of experience
        yoe = record.get("years_experience") or record.get("years_of_experience")
        if yoe is not None:
            try:
                yoe = float(yoe)
            except (ValueError, TypeError):
                yoe = None

        # Headline
        headline = record.get("headline") or record.get("title") or record.get("Headline")

        candidate = RawCandidate(
            source_id=source_type,
            full_name=name,
            emails=emails_raw,
            phones=phones_raw,
            location_city=city,
            location_region=region,
            location_country=country,
            linkedin_url=linkedin,
            github_url=github,
            portfolio_url=portfolio,
            skills=skills_raw,
            experience=experience,
            education=education,
            years_experience=yoe,
            headline=headline,
            raw_data=record,
        )

        return candidate

    # -----------------------------------------------------------------
    # Stage 3: Normalize
    # -----------------------------------------------------------------

    def _stage_3_normalize(
        self, candidates: list[RawCandidate]
    ) -> list[RawCandidate]:
        """Normalize all fields in raw candidates.

        This stage applies normalizers to clean up data before merging:
        - Phone numbers -> E.164
        - Skills -> canonical names
        - Location fields -> structured {city, region, country}

        We normalize in-place on the RawCandidate because creating copies
        for hundreds of candidates would be wasteful, and the raw data is
        preserved in the raw_data field for provenance.
        """
        start = self._timed_stage("3_normalize")

        for candidate in candidates:
            try:
                # Normalize phones
                normalized_phones: list[str] = []
                for phone in candidate.phones:
                    norm = normalize_phone(phone)
                    if norm:
                        normalized_phones.append(norm)
                candidate.phones = normalized_phones

                # Normalize skills
                candidate.skills = normalize_skills(candidate.skills)

                # Location normalization is already done during extraction
                # (in _extract_candidate), but we re-validate here
                if candidate.location_country:
                    loc = normalize_location_fields(
                        city=candidate.location_city,
                        region=candidate.location_region,
                        country=candidate.location_country,
                    )
                    candidate.location_city = loc.get("city")
                    candidate.location_region = loc.get("region")
                    candidate.location_country = loc.get("country")

            except Exception as exc:
                logger.error(
                    "Normalization failed for candidate '%s' from %s: %s",
                    candidate.full_name, candidate.source_id, exc,
                    exc_info=True,
                )

        self._end_stage("3_normalize", start, len(candidates))
        return candidates

    # -----------------------------------------------------------------
    # Stage 4: Match & Merge
    # -----------------------------------------------------------------

    def _stage_4_merge(
        self, candidates: list[RawCandidate]
    ) -> list[CanonicalProfile]:
        """Match candidates across sources and merge into canonical profiles."""
        start = self._timed_stage("4_merge")
        profiles = match_and_merge(candidates)
        self._end_stage("4_merge", start, len(profiles))
        return profiles

    # -----------------------------------------------------------------
    # Stage 5: Confidence Scoring
    # -----------------------------------------------------------------

    def _stage_5_score(
        self, profiles: list[CanonicalProfile]
    ) -> list[CanonicalProfile]:
        """Score confidence for all profiles."""
        start = self._timed_stage("5_confidence")

        scored: list[CanonicalProfile] = []
        for profile in profiles:
            try:
                scored.append(score_profile(profile))
            except Exception as exc:
                logger.error(
                    "Confidence scoring failed for '%s': %s",
                    profile.full_name, exc, exc_info=True,
                )
                scored.append(profile)  # keep the unscored profile

        self._end_stage("5_confidence", start, len(scored))
        return scored

    # -----------------------------------------------------------------
    # Stage 6: Projection
    # -----------------------------------------------------------------

    def _stage_6_project(
        self, profiles: list[CanonicalProfile]
    ) -> list[dict[str, Any]]:
        """Project profiles to the configured output shape."""
        start = self._timed_stage("6_project")
        projected = project_many(profiles, self.output_config)
        self._end_stage("6_project", start, len(projected))
        return projected

    # -----------------------------------------------------------------
    # Stage 7: Validate & Emit
    # -----------------------------------------------------------------

    def _stage_7_validate(
        self, projected: list[dict[str, Any]],
        output_path: str | None = None,
    ) -> list[dict[str, Any]]:
        """Validate outputs and optionally write to file.

        Validation results are attached to each output dict under
        '_validation' key so consumers can inspect per-record issues.
        """
        start = self._timed_stage("7_validate")

        validations = validate_many(projected, self.output_config)

        # Attach validation results to outputs
        results: list[dict[str, Any]] = []
        error_count = 0
        warning_count = 0

        for output, validation in zip(projected, validations):
            output["_validation"] = validation.to_dict()
            results.append(output)

            if not validation.is_valid:
                error_count += 1
                logger.warning(
                    "Validation FAILED for '%s': %s",
                    output.get("full_name", "unknown"),
                    validation.errors,
                )
            if validation.warnings:
                warning_count += 1

        # Write output if path specified
        if output_path and results:
            try:
                output_dir = Path(output_path).parent
                output_dir.mkdir(parents=True, exist_ok=True)

                with open(output_path, "w", encoding="utf-8") as f:
                    json.dump(results, f, indent=2, ensure_ascii=False, default=str)

                logger.info("    Output written to %s", output_path)
            except Exception as exc:
                logger.error("Failed to write output to %s: %s", output_path, exc)

        self._end_stage("7_validate", start, len(results))
        logger.info(
            "    Validation summary: %d valid, %d with errors, %d with warnings",
            len(results) - error_count, error_count, warning_count,
        )

        return results
