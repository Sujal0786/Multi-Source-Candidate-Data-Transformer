"""
Abstract base class for all source extractors.

Design Pattern: Strategy
    Each extractor encapsulates source-specific parsing logic behind a uniform
    ``extract()`` interface.  This satisfies the Open/Closed Principle - new
    sources (LinkedIn CSV, Indeed scrape, etc.) can be added by subclassing
    ``BaseExtractor`` without touching any existing code.

Robustness Contract:
    * ``extract()`` may raise on truly unexpected errors.
    * ``safe_extract()`` wraps ``extract()`` in a blanket try/except so a
      corrupt or malformed source *never* crashes the pipeline.  It logs the
      error and returns an empty list instead.

    The pipeline always calls ``safe_extract()``, while tests may call
    ``extract()`` directly to assert specific exceptions.
"""

from abc import ABC, abstractmethod
from typing import List
import logging

from src.models import RawCandidate

logger = logging.getLogger(__name__)


class BaseExtractor(ABC):
    """Abstract base class for all source extractors.

    Subclasses must:
        1. Set ``SOURCE_ID`` to a unique, human-readable identifier.
        2. Implement ``extract()`` which reads a file (or other resource) and
           returns a list of ``RawCandidate`` objects.

    The caller should use ``safe_extract()`` in production to guarantee
    fault-tolerance.
    """

    SOURCE_ID: str = 'unknown'

    @abstractmethod
    def extract(self, source_path: str) -> List[RawCandidate]:
        """Extract candidates from *source_path*.

        Args:
            source_path: Filesystem path to the source file, or a string
                         identifier (e.g., a username) depending on the
                         extractor.

        Returns:
            A list of ``RawCandidate`` objects.  May be empty if the source
            contains no usable data.

        Raises:
            Any exception - the caller is expected to use ``safe_extract()``
            in production.
        """
        pass

    def safe_extract(self, source_path: str) -> List[RawCandidate]:
        """Fault-tolerant wrapper around ``extract()``.

        Why a separate method instead of a decorator?
            Keeping ``extract()`` un-wrapped lets unit tests assert that
            specific exceptions are raised for specific bad inputs, while
            the pipeline still gets a crash-proof entry point.

        Returns:
            List of ``RawCandidate`` - empty on failure.
        """
        try:
            candidates = self.extract(source_path)
            logger.info(
                '[%s] Extracted %d candidate(s) from %s',
                self.SOURCE_ID,
                len(candidates),
                source_path,
            )
            return candidates
        except Exception as exc:
            logger.warning(
                '[%s] Failed to extract from %s: %s',
                self.SOURCE_ID,
                source_path,
                exc,
            )
            return []
