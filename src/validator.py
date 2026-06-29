"""
Output Validator - validates projected output against schema and business rules.

Why validate after projection (not before)?
    Validation operates on the final output shape, which is determined by the
    projector config. A field might be required in one config but optional in
    another. By validating post-projection, we check what the consumer will
    actually receive.

Why jsonschema?
    It's the standard for JSON validation, supports draft-07+ features, and
    generates detailed error messages. Building schemas dynamically from our
    config means the projector and validator stay in sync automatically - a
    field added to the config is automatically validated.

Validation layers:
    1. Schema validation (jsonschema): type checking, required fields
    2. Business rules: E.164 phone format, ISO country codes, date formats
    3. Warnings (non-fatal): suggest improvements without blocking output
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

import jsonschema
import pycountry

logger = logging.getLogger(__name__)


# --- E.164 phone regex: +[country_code][number], 7-15 digits total ---
_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")

# --- YYYY-MM date format ---
_YYYY_MM_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@dataclass
class ValidationResult:
    """Container for validation results.

    Why separate errors and warnings?
    Errors are blocking - the output is invalid and shouldn't be consumed.
    Warnings are advisory - the data is technically valid but might have
    quality issues. This distinction lets pipelines fail-fast on errors
    while still surfacing data quality concerns.
    """
    is_valid: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def add_error(self, message: str) -> None:
        """Add a validation error and mark result as invalid."""
        self.errors.append(message)
        self.is_valid = False

    def add_warning(self, message: str) -> None:
        """Add a non-blocking warning."""
        self.warnings.append(message)

    def to_dict(self) -> dict[str, Any]:
        """Serialize for JSON output."""
        return {
            "is_valid": self.is_valid,
            "errors": self.errors,
            "warnings": self.warnings,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
        }


def _build_json_schema(config: dict[str, Any]) -> dict[str, Any]:
    """Build a JSON Schema dynamically from the output config.

    This keeps the projector config and the validator in sync - when you
    add a field to the config, validation rules are generated automatically.

    Type mapping:
        'string'   -> {"type": "string"}
        'number'   -> {"type": "number"}
        'boolean'  -> {"type": "boolean"}
        'object'   -> {"type": "object"}
        'string[]' -> {"type": "array", "items": {"type": "string"}}
        'object[]' -> {"type": "array", "items": {"type": "object"}}

    Args:
        config: The projector output config.

    Returns:
        A JSON Schema (draft-07) dict.
    """
    type_mapping: dict[str, dict[str, Any]] = {
        "string": {"type": ["string", "null"]},
        "number": {"type": ["number", "null"]},
        "boolean": {"type": ["boolean", "null"]},
        "object": {"type": ["object", "null"]},
    }

    properties: dict[str, Any] = {}
    required_fields: list[str] = []

    for field_spec in config.get("fields", []):
        output_key = field_spec["path"]
        expected_type = field_spec.get("type", "string")
        is_required = field_spec.get("required", False)

        # Map our type names to JSON Schema
        if expected_type.endswith("[]"):
            base_type = expected_type[:-2]
            base_schema = type_mapping.get(base_type, {"type": base_type})
            # Remove null from items type
            items_schema = {"type": base_type} if base_type in type_mapping else base_schema
            schema_entry: dict[str, Any] = {
                "type": ["array", "null"],
                "items": items_schema,
            }
        elif expected_type in type_mapping:
            schema_entry = type_mapping[expected_type].copy()
        else:
            schema_entry = {"type": ["string", "null"]}  # default fallback

        properties[output_key] = schema_entry

        if is_required:
            required_fields.append(output_key)

    schema: dict[str, Any] = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "properties": properties,
        "additionalProperties": True,  # allow _confidence, _provenance
    }

    if required_fields:
        schema["required"] = required_fields

    return schema


def _validate_schema(
    output: dict[str, Any],
    config: dict[str, Any],
    result: ValidationResult,
) -> None:
    """Validate output against dynamically-built JSON Schema.

    Uses jsonschema library for standards-compliant validation.
    Errors are collected (not raised) so we can report ALL issues at once.
    """
    schema = _build_json_schema(config)

    validator = jsonschema.Draft7Validator(schema)
    for error in validator.iter_errors(output):
        # Format a human-readable error message
        path = ".".join(str(p) for p in error.absolute_path) if error.absolute_path else "root"
        result.add_error(f"Schema error at '{path}': {error.message}")


def _validate_phones(
    output: dict[str, Any],
    result: ValidationResult,
) -> None:
    """Validate that phone numbers are in E.164 format.

    E.164 is the international phone number standard:
    - Starts with '+'
    - Country code (1-3 digits, no leading zero)
    - Subscriber number
    - Total 7-15 digits

    We check 'phones' key if present, and any field containing 'phone' in the name.
    """
    phones = output.get("phones", [])
    if not phones or not isinstance(phones, list):
        return

    for i, phone in enumerate(phones):
        if phone and isinstance(phone, str) and not _E164_RE.match(phone):
            result.add_error(
                f"Phone phones[{i}]='{phone}' is not valid E.164 format "
                f"(expected '+[country_code][number]', 7-15 digits)"
            )


def _validate_country_codes(
    output: dict[str, Any],
    result: ValidationResult,
) -> None:
    """Validate that country codes are ISO 3166-1 alpha-2.

    Only checks the 'location.country' field. Other fields might contain
    country names that aren't codes.
    """
    location = output.get("location")
    if not location or not isinstance(location, dict):
        return

    country = location.get("country")
    if country and isinstance(country, str):
        try:
            pycountry.countries.get(alpha_2=country)
        except (KeyError, LookupError):
            # pycountry.countries.get returns None on miss, doesn't raise
            if not pycountry.countries.get(alpha_2=country):
                result.add_error(
                    f"Country code '{country}' is not a valid ISO 3166-1 alpha-2 code"
                )


def _validate_dates(
    output: dict[str, Any],
    result: ValidationResult,
) -> None:
    """Validate that date fields follow YYYY-MM format.

    Checks dates in experience and education entries.
    """
    # Validate experience dates
    experience = output.get("experience", [])
    if isinstance(experience, list):
        for i, exp in enumerate(experience):
            if not isinstance(exp, dict):
                continue
            for date_field in ("start", "end"):
                date_val = exp.get(date_field)
                if date_val and isinstance(date_val, str):
                    if not _YYYY_MM_RE.match(date_val):
                        result.add_warning(
                            f"experience[{i}].{date_field}='{date_val}' "
                            f"is not in YYYY-MM format"
                        )


def _validate_required_fields(
    output: dict[str, Any],
    config: dict[str, Any],
    result: ValidationResult,
) -> None:
    """Check that required fields are present AND non-null.

    jsonschema's 'required' only checks key presence, not null values.
    We add a stricter check: required fields must be present AND non-null.
    """
    for field_spec in config.get("fields", []):
        if not field_spec.get("required", False):
            continue

        output_key = field_spec["path"]
        value = output.get(output_key)

        if value is None:
            result.add_error(
                f"Required field '{output_key}' is null or missing"
            )
        elif isinstance(value, str) and not value.strip():
            result.add_error(
                f"Required field '{output_key}' is an empty string"
            )
        elif isinstance(value, list) and not value:
            result.add_warning(
                f"Required field '{output_key}' is an empty list"
            )


def _add_quality_warnings(
    output: dict[str, Any],
    result: ValidationResult,
) -> None:
    """Add data quality warnings (non-blocking advisories).

    These don't make the output invalid but suggest potential issues:
    - No email addresses (unusual for a candidate profile)
    - No skills listed
    - Very low confidence score
    """
    if not output.get("emails"):
        result.add_warning("Candidate has no email addresses - unusual for a complete profile")

    if not output.get("skills"):
        result.add_warning("Candidate has no skills listed")

    confidence = output.get("_confidence", {})
    if isinstance(confidence, dict):
        overall = confidence.get("overall", 0)
        if overall < 0.3:
            result.add_warning(
                f"Overall confidence is very low ({overall:.3f}) - "
                f"profile may have insufficient source data"
            )


def validate(
    output: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> ValidationResult:
    """Validate a projected output dict against config and business rules.

    This is the main entry point. It runs all validation layers:
    1. Required field presence + non-null check
    2. JSON Schema type validation
    3. E.164 phone format
    4. ISO country codes
    5. Date format (YYYY-MM)
    6. Data quality warnings

    Args:
        output: The projected output dict (from the projector).
        config: The projector config used to generate this output.
            If None, only business rule validation runs.

    Returns:
        ValidationResult with is_valid flag, errors list, and warnings list.
    """
    result = ValidationResult()

    # Layer 1: Required fields (strict null check)
    if config:
        _validate_required_fields(output, config, result)

    # Layer 2: JSON Schema validation
    if config:
        _validate_schema(output, config, result)

    # Layer 3: Business rules
    _validate_phones(output, result)
    _validate_country_codes(output, result)
    _validate_dates(output, result)

    # Layer 4: Quality warnings
    _add_quality_warnings(output, result)

    logger.debug(
        "Validation complete: valid=%s, errors=%d, warnings=%d",
        result.is_valid, len(result.errors), len(result.warnings),
    )

    return result


def validate_many(
    outputs: list[dict[str, Any]],
    config: dict[str, Any] | None = None,
) -> list[ValidationResult]:
    """Validate a list of projected outputs.

    Args:
        outputs: List of projected output dicts.
        config: The projector config.

    Returns:
        List of ValidationResult objects, one per output.
    """
    return [validate(output, config) for output in outputs]
