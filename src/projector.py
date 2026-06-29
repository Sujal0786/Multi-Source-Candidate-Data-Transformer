"""
Configurable Output Projector - transforms canonical profiles into custom shapes.

Why a projector?
    Different downstream consumers need different views of the same data.
    An ATS import needs {name, email, phone}. A ML pipeline needs
    {skills[], experience[].company}. A recruiter dashboard needs everything
    plus confidence scores.

    Rather than writing separate serializers for each consumer, the projector
    accepts a JSON config that declares the desired output shape. This is the
    KEY differentiator - it turns a rigid pipeline into a flexible data
    platform.

Architecture:
    The projector is a pure function: CanonicalProfile + Config -> dict.
    It has zero side effects and no I/O. This makes it trivially testable
    and composable.

Path resolution syntax:
    - 'full_name'        -> profile.full_name (simple attribute)
    - 'emails[0]'        -> profile.emails[0] (list index)
    - 'skills[].name'    -> [s.name for s in profile.skills] (list projection)
    - 'location.city'    -> profile.location['city'] (nested dict)
    - 'links.github'     -> profile.links['github'] (nested dict)

    This mini-DSL is intentionally limited to avoid Turing-complete configs.
    We want configs to be declarative, not imperative.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict
from typing import Any

from src.models import CanonicalProfile

logger = logging.getLogger(__name__)


# Default output config - includes everything
DEFAULT_CONFIG: dict[str, Any] = {
    "fields": [
        {"path": "candidate_id", "type": "string", "required": True},
        {"path": "full_name", "type": "string", "required": True},
        {"path": "emails", "type": "string[]"},
        {"path": "phones", "type": "string[]"},
        {"path": "location", "type": "object"},
        {"path": "links", "type": "object"},
        {"path": "headline", "type": "string"},
        {"path": "years_experience", "type": "number"},
        {"path": "skills", "type": "object[]"},
        {"path": "experience", "type": "object[]"},
        {"path": "education", "type": "object[]"},
    ],
    "include_confidence": True,
    "include_provenance": True,
    "on_missing": "null",
}


def _resolve_path(obj: Any, path: str) -> Any:
    """Resolve a dot/bracket path against a profile-like object.

    Supports:
    - 'field'           -> getattr or dict key
    - 'field[0]'        -> list index access
    - 'field[].sub'     -> list projection (map over items)
    - 'field.sub'       -> nested dict/attr access
    - 'field.sub[0]'    -> nested + index

    Why hand-roll instead of using jsonpath-ng?
    jsonpath-ng adds a dependency and is overkill for the 5 patterns we
    actually need. This ~40-line resolver covers our use cases and is
    easier to debug.

    Args:
        obj: The object to resolve against (dict or dataclass-like).
        path: The path string (e.g., 'skills[].name', 'emails[0]').

    Returns:
        The resolved value, or None if the path doesn't exist.
    """
    if not path:
        return obj

    # Split on '.' but preserve bracket expressions
    # E.g., 'skills[].name' -> ['skills[]', 'name']
    # E.g., 'emails[0]' -> ['emails[0]']
    parts = re.split(r"\.(?![^\[]*\])", path)

    current = obj
    for part in parts:
        if current is None:
            return None

        # Check for list projection: 'field[]' or 'field[].sub'
        bracket_match = re.match(r"^(\w+)\[(\d*)\]$", part)

        if bracket_match:
            field_name = bracket_match.group(1)
            index_str = bracket_match.group(2)

            # Get the field value
            current = _get_attr_or_key(current, field_name)
            if current is None:
                return None

            if index_str:
                # Specific index: 'emails[0]'
                idx = int(index_str)
                if isinstance(current, list) and 0 <= idx < len(current):
                    current = current[idx]
                else:
                    return None
            else:
                # Empty brackets: 'skills[]' - this is a projection marker
                # The rest of the path will be resolved against each item
                remaining_parts = parts[parts.index(part) + 1:]
                remaining_path = ".".join(remaining_parts)
                if remaining_path and isinstance(current, list):
                    return [_resolve_path(item, remaining_path) for item in current]
                # If no remaining path, return the list as-is
                return current
        else:
            current = _get_attr_or_key(current, part)

    return current


def _get_attr_or_key(obj: Any, name: str) -> Any:
    """Get a value by attribute name or dict key.

    Tries dict key first (more common in our data), then attribute.
    This dual approach handles both raw dicts and dataclass instances.
    """
    if isinstance(obj, dict):
        return obj.get(name)

    # Try attribute access (for dataclasses)
    try:
        return getattr(obj, name)
    except AttributeError:
        return None


def _convert_profile_to_dict(profile: CanonicalProfile) -> dict[str, Any]:
    """Convert a CanonicalProfile to a flat dict for path resolution.

    We use the profile's to_dict() method if available, otherwise
    fall back to dataclasses.asdict(). The to_dict() method is preferred
    because it's hand-optimized and handles nested dataclasses correctly.
    """
    if hasattr(profile, "to_dict"):
        return profile.to_dict()
    return asdict(profile)


def _check_type(value: Any, expected_type: str) -> bool:
    """Check if a value matches the expected type from config.

    Type strings: 'string', 'number', 'boolean', 'object',
                  'string[]', 'number[]', 'object[]'

    Args:
        value: The value to check.
        expected_type: The expected type string.

    Returns:
        True if the value matches, False otherwise.
    """
    if value is None:
        return True  # None is valid for any type (handled by 'required' check)

    type_map: dict[str, type | tuple[type, ...]] = {
        "string": str,
        "number": (int, float),
        "boolean": bool,
        "object": dict,
    }

    # Array types
    if expected_type.endswith("[]"):
        if not isinstance(value, list):
            return False
        base_type = expected_type[:-2]
        if base_type in type_map:
            return all(isinstance(item, type_map[base_type]) for item in value)
        return True

    # Scalar types
    if expected_type in type_map:
        return isinstance(value, type_map[expected_type])

    return True  # Unknown type - pass through


def project(
    profile: CanonicalProfile,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Project a CanonicalProfile to a custom output shape.

    This is the main entry point. It takes a canonical profile and a config
    dict, and returns a new dict containing only the requested fields in
    the requested shape.

    Args:
        profile: The scored CanonicalProfile.
        config: Output configuration dict. See DEFAULT_CONFIG for structure.
            If None, uses DEFAULT_CONFIG.

    Returns:
        Dict conforming to the output config.

    Raises:
        ValueError: If on_missing='error' and a required field is missing.

    Example config:
        {
            "fields": [
                {"path": "full_name", "type": "string", "required": true},
                {"path": "primary_email", "from": "emails[0]", "type": "string"},
                {"path": "skills", "from": "skills[].name", "type": "string[]"},
            ],
            "include_confidence": true,
            "include_provenance": false,
            "on_missing": "null"
        }
    """
    if config is None:
        config = DEFAULT_CONFIG

    on_missing: str = config.get("on_missing", "null")
    include_confidence: bool = config.get("include_confidence", True)
    include_provenance: bool = config.get("include_provenance", False)

    # Convert profile to dict for path resolution
    profile_dict = _convert_profile_to_dict(profile)

    result: dict[str, Any] = {}

    for field_spec in config.get("fields", []):
        output_key = field_spec["path"]
        source_path = field_spec.get("from", output_key)
        expected_type = field_spec.get("type", "string")
        required = field_spec.get("required", False)

        # Resolve the value from the profile
        value = _resolve_path(profile_dict, source_path)

        # Apply normalization if specified
        normalize = field_spec.get("normalize")
        if normalize and value is not None:
            value = _apply_normalization(value, normalize)

        # Handle missing values
        if value is None or (isinstance(value, (list, dict)) and not value):
            if on_missing == "error" and required:
                raise ValueError(
                    f"Required field '{output_key}' is missing or empty "
                    f"(resolved from path '{source_path}')"
                )
            elif on_missing == "omit":
                continue  # Skip this field entirely
            else:  # 'null'
                result[output_key] = None
        else:
            result[output_key] = value

    # Optionally include confidence scores
    if include_confidence:
        result["_confidence"] = {
            "overall": profile.overall_confidence,
            "per_field": getattr(profile, "field_confidence", {}),
        }

    # Optionally include provenance
    if include_provenance:
        result["_provenance"] = [
            {"field": p.field, "source": p.source, "method": p.method}
            for p in profile.provenance
        ]

    return result


def _apply_normalization(value: Any, normalize: str) -> Any:
    """Apply a named normalization to a field value.

    Currently supported normalizations:
    - 'canonical': canonicalize skill names (for re-normalization)
    - 'lowercase': lowercase strings/lists of strings
    - 'uppercase': uppercase strings/lists of strings
    - 'strip': strip whitespace

    This is an extensibility point - new normalizations can be added
    by registering a function here.

    Args:
        value: The value to normalize.
        normalize: The normalization name.

    Returns:
        The normalized value.
    """
    if normalize in ("E164", "E-164", "E.164"):
        return value

    if normalize == "canonical":
        from src.normalizers.skills import canonicalize_skill
        if isinstance(value, list):
            return [canonicalize_skill(v) if isinstance(v, str) else v for v in value]
        if isinstance(value, str):
            return canonicalize_skill(value)
        return value

    if normalize == "lowercase":
        if isinstance(value, list):
            return [v.lower() if isinstance(v, str) else v for v in value]
        if isinstance(value, str):
            return value.lower()
        return value

    if normalize == "uppercase":
        if isinstance(value, list):
            return [v.upper() if isinstance(v, str) else v for v in value]
        if isinstance(value, str):
            return value.upper()
        return value

    if normalize == "strip":
        if isinstance(value, list):
            return [v.strip() if isinstance(value, str) else v for v in value]
        if isinstance(value, str):
            return value.strip()
        return value

    logger.warning("Unknown normalization '%s' - passing value through", normalize)
    return value


def project_many(
    profiles: list[CanonicalProfile],
    config: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Project a list of profiles to custom output shape.

    Convenience wrapper that applies project() to each profile.
    Errors on individual profiles are caught and logged - we never
    crash the pipeline because one profile has bad data.

    Args:
        profiles: List of scored CanonicalProfiles.
        config: Output configuration dict.

    Returns:
        List of projected dicts.
    """
    results: list[dict[str, Any]] = []

    for profile in profiles:
        try:
            projected = project(profile, config)
            results.append(projected)
        except ValueError as exc:
            logger.error(
                "Projection failed for candidate '%s' (id=%s): %s",
                profile.full_name, profile.candidate_id, exc,
            )
        except Exception as exc:
            logger.error(
                "Unexpected error projecting candidate '%s': %s",
                profile.full_name, exc, exc_info=True,
            )

    return results


class OutputProjector:
    """Class wrapper around project() for backward/test compatibility."""
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config

    def project(self, profile: CanonicalProfile) -> dict[str, Any]:
        return project(profile, self.config)

    def project_many(self, profiles: list[CanonicalProfile]) -> list[dict[str, Any]]:
        return project_many(profiles, self.config)

