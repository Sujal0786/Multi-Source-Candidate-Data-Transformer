"""
GitHub Extractor - enriches candidate profiles from GitHub's public API.

Operating Modes:
    1. **Online (API)**: Given a ``.txt`` file (one username per line) or a
       bare username string, this extractor calls the GitHub REST API:
       - ``GET /users/{username}``           -> name, bio, location, email, etc.
       - ``GET /users/{username}/repos``     -> repository metadata
       - ``GET /repos/{owner}/{repo}/languages`` -> per-repo language breakdown

    2. **Offline (cache)**: Given a ``.json`` file, the extractor loads
       pre-fetched API responses directly.  This allows demos and CI tests to
       run without internet access or API tokens.

       Expected JSON schema for offline mode::

           [
               {
                   "username": "octocat",
                   "profile": { <GET /users/octocat response> },
                   "repos": [ <GET /users/octocat/repos response> ],
                   "languages": { "repo_name": {"Python": 12345, ...}, ... }
               },
               ...
           ]

Rate Limiting:
    GitHub's unauthenticated rate limit is 60 requests/hour.  The extractor
    checks the ``x-ratelimit-remaining`` header after each request and stops
    early with a warning if the budget is exhausted.  To raise the limit to
    5,000 req/hr, set the ``GITHUB_TOKEN`` environment variable.

Skill Extraction:
    Languages are ranked by total bytes across all non-fork repos.  We take
    the top N languages as skills.  This is a heuristic - it tells us what
    a developer has *written*, not necessarily what they're *expert* in.

Why preserve ``raw_data``?
    The full API response is stored so downstream stages can pull additional
    fields (e.g., follower count, repo descriptions) without re-fetching.
"""

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.extractors.base import BaseExtractor
from src.models import RawCandidate

logger = logging.getLogger(__name__)

# GitHub API base URL - factored out for easy mocking in tests
_API_BASE = 'https://api.github.com'

# Maximum repos whose languages we'll fetch (top N by stars)
_MAX_LANGUAGE_REPOS = 5

# Default request timeout in seconds
_REQUEST_TIMEOUT = 10


class GitHubExtractor(BaseExtractor):
    """Extracts candidate data from GitHub user profiles.

    Supports online (live API) and offline (.json cache) modes.

    Usage:
        extractor = GitHubExtractor()

        # Online - .txt file with usernames
        candidates = extractor.safe_extract('github_usernames.txt')

        # Online - bare username
        candidates = extractor.safe_extract('octocat')

        # Offline - pre-fetched JSON cache
        candidates = extractor.safe_extract('github_cache.json')
    """

    SOURCE_ID: str = 'github_api'

    def __init__(self) -> None:
        """Initialize with optional auth token from environment."""
        self._token: Optional[str] = os.environ.get('GITHUB_TOKEN')
        # Track remaining rate limit across multiple API calls
        self._rate_limit_remaining: Optional[int] = None

    def extract(self, source_path: str) -> List[RawCandidate]:
        """Route to online or offline extraction based on input type.

        Args:
            source_path: One of:
                - Path to a ``.txt`` file (one GitHub username per line)
                - Path to a ``.json`` file (pre-fetched cache)
                - A bare GitHub username string

        Returns:
            List of ``RawCandidate`` objects.
        """
        path = Path(source_path)

        # Offline mode: JSON cache file
        if path.suffix.lower() == '.json' and path.exists():
            logger.info('[%s] Offline mode - loading from cache: %s', self.SOURCE_ID, source_path)
            return self._extract_from_cache(path)

        # Online mode: .txt file with usernames
        if path.suffix.lower() == '.txt' and path.exists():
            usernames = self._read_usernames(path)
            return self._extract_online(usernames)

        # Online mode: bare username string (no file extension / file doesn't exist)
        if not path.exists() and not path.suffix:
            username = source_path.strip().lstrip('@')
            if username:
                return self._extract_online([username])

        logger.warning('[%s] Unrecognised input: %s', self.SOURCE_ID, source_path)
        return []

    # -----------------------------------------------------------------------
    # Offline (cache) mode
    # -----------------------------------------------------------------------

    def _extract_from_cache(self, path: Path) -> List[RawCandidate]:
        """Load pre-fetched GitHub data from a JSON cache file.

        The cache may be a single object or an array of objects.
        Each object should have: username, profile, repos, languages.
        """
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.warning('[%s] Failed to parse cache file %s: %s', self.SOURCE_ID, path, exc)
            return []

        records = data if isinstance(data, list) else [data]
        candidates: List[RawCandidate] = []

        for record in records:
            if not isinstance(record, dict):
                continue

            profile = record.get('profile', {})
            repos = record.get('repos', [])
            languages_map = record.get('languages', {})
            username = record.get('username', profile.get('login', ''))

            # Aggregate languages across all repos in the cache
            aggregated_langs = self._aggregate_languages_from_cache(languages_map)

            candidate = self._build_candidate(
                username=username,
                profile=profile,
                repos=repos if isinstance(repos, list) else [],
                aggregated_languages=aggregated_langs,
            )
            if candidate is not None:
                candidates.append(candidate)

        return candidates

    @staticmethod
    def _aggregate_languages_from_cache(languages_map: Dict[str, Dict[str, int]]) -> Dict[str, int]:
        """Sum language byte counts across all cached repos."""
        totals: Dict[str, int] = {}
        if not isinstance(languages_map, dict):
            return totals
        for _repo, langs in languages_map.items():
            if not isinstance(langs, dict):
                continue
            for lang, bytes_count in langs.items():
                try:
                    totals[lang] = totals.get(lang, 0) + int(bytes_count)
                except (ValueError, TypeError):
                    continue
        return totals

    # -----------------------------------------------------------------------
    # Online (API) mode
    # -----------------------------------------------------------------------

    def _extract_online(self, usernames: List[str]) -> List[RawCandidate]:
        """Fetch GitHub profiles via the REST API for each username, with local cache fallback."""
        candidates: List[RawCandidate] = []
        
        # Check for local cache directories
        cache_dirs = [
            Path('github_cache'),
            Path('sample-data/github_cache'),
            Path('sample_inputs/github_cache'),
            Path('inputs/github_cache'),
            Path('.')
        ]
        
        remaining_usernames = []
        for username in usernames:
            # Look for username.json in any of the cache directories
            cached_file = None
            for d in cache_dirs:
                possible_file = d / f'{username}.json'
                if possible_file.exists():
                    cached_file = possible_file
                    break
            
            if cached_file:
                logger.info('[%s] Local cache fallback found for username %s: %s', self.SOURCE_ID, username, cached_file)
                candidates.extend(self._extract_from_cache(cached_file))
            else:
                remaining_usernames.append(username)
                
        if not remaining_usernames:
            return candidates

        # Lazy import - ``requests`` may not be installed in minimal envs
        try:
            import requests  # noqa: F811
        except ImportError:
            logger.warning(
                '[%s] `requests` library not installed. '
                'Install it (`pip install requests`) or use offline .json mode.',
                self.SOURCE_ID,
            )
            return candidates

        session = requests.Session()

        # Set auth header if token is available
        if self._token:
            session.headers['Authorization'] = f'token {self._token}'
        session.headers['Accept'] = 'application/vnd.github.v3+json'

        for username in remaining_usernames:
            if self._is_rate_limited():
                logger.warning('[%s] Rate limit exhausted, stopping early.', self.SOURCE_ID)
                break

            candidate = self._fetch_user(session, username)
            if candidate is not None:
                candidates.append(candidate)

        return candidates

    def _fetch_user(self, session: Any, username: str) -> Optional[RawCandidate]:
        """Fetch profile, repos, and languages for a single user."""
        import requests

        # 1. User profile
        profile = self._api_get(session, f'{_API_BASE}/users/{username}')
        if profile is None:
            return None

        # 2. Repos (sorted by most recently updated)
        repos = self._api_get(session, f'{_API_BASE}/users/{username}/repos', params={
            'sort': 'updated',
            'per_page': 30,
        }) or []

        # 3. Languages for top repos (by stars, non-fork)
        aggregated_languages = self._fetch_top_repo_languages(session, username, repos)

        return self._build_candidate(
            username=username,
            profile=profile if isinstance(profile, dict) else {},
            repos=repos if isinstance(repos, list) else [],
            aggregated_languages=aggregated_languages,
        )

    def _fetch_top_repo_languages(
        self, session: Any, username: str, repos: List[dict]
    ) -> Dict[str, int]:
        """Fetch language breakdowns for the top-starred non-fork repos."""
        if not isinstance(repos, list):
            return {}

        # Filter out forks and sort by stargazers_count descending
        own_repos = [
            r for r in repos
            if isinstance(r, dict) and not r.get('fork', False)
        ]
        own_repos.sort(key=lambda r: r.get('stargazers_count', 0), reverse=True)
        top_repos = own_repos[:_MAX_LANGUAGE_REPOS]

        aggregated: Dict[str, int] = {}
        for repo in top_repos:
            repo_name = repo.get('name', '')
            if not repo_name:
                continue
            if self._is_rate_limited():
                break

            langs = self._api_get(
                session,
                f'{_API_BASE}/repos/{username}/{repo_name}/languages',
            )
            if isinstance(langs, dict):
                for lang, byte_count in langs.items():
                    try:
                        aggregated[lang] = aggregated.get(lang, 0) + int(byte_count)
                    except (ValueError, TypeError):
                        continue

        return aggregated

    def _api_get(self, session: Any, url: str, params: Optional[dict] = None) -> Any:
        """Make a GET request with error handling and rate-limit tracking.

        Returns parsed JSON on success, None on failure.
        """
        import requests

        try:
            resp = session.get(url, params=params, timeout=_REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            logger.warning('[%s] Network error for %s: %s', self.SOURCE_ID, url, exc)
            return None

        # Track rate limit
        remaining = resp.headers.get('x-ratelimit-remaining')
        if remaining is not None:
            try:
                self._rate_limit_remaining = int(remaining)
            except ValueError:
                pass

        if resp.status_code == 404:
            logger.debug('[%s] 404 Not Found: %s', self.SOURCE_ID, url)
            return None
        if resp.status_code == 403 and self._rate_limit_remaining == 0:
            logger.warning('[%s] Rate limited by GitHub.', self.SOURCE_ID)
            return None
        if resp.status_code != 200:
            logger.warning(
                '[%s] HTTP %d for %s', self.SOURCE_ID, resp.status_code, url,
            )
            return None

        try:
            return resp.json()
        except ValueError:
            return None

    def _is_rate_limited(self) -> bool:
        """Check if we've exhausted our GitHub API rate limit."""
        return self._rate_limit_remaining is not None and self._rate_limit_remaining <= 0

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    @staticmethod
    def _read_usernames(path: Path) -> List[str]:
        """Read a .txt file and return non-empty, stripped usernames."""
        lines = path.read_text(encoding='utf-8').splitlines()
        usernames: List[str] = []
        for line in lines:
            username = line.strip().lstrip('@')
            # Skip empty lines and comments
            if username and not username.startswith('#'):
                usernames.append(username)
        return usernames

    def _build_candidate(
        self,
        username: str,
        profile: Dict[str, Any],
        repos: List[dict],
        aggregated_languages: Dict[str, int],
    ) -> Optional[RawCandidate]:
        """Assemble a ``RawCandidate`` from GitHub API data.

        Args:
            username: GitHub login.
            profile: Response from ``GET /users/{username}``.
            repos: Response from ``GET /users/{username}/repos``.
            aggregated_languages: Merged language byte counts across repos.

        Returns:
            A ``RawCandidate`` or None if there's no usable data.
        """
        if not profile and not repos:
            return None

        # Parse location string  (e.g., "San Francisco, CA")
        city, region = self._parse_location(profile.get('location') or '')

        # Rank languages by total byte count and take them as skills
        skills = self._languages_to_skills(aggregated_languages)

        # Email: GitHub only exposes it if the user has made it public
        emails: List[str] = []
        email = profile.get('email')
        if email and isinstance(email, str) and email.strip():
            emails.append(email.strip())

        # Blog / portfolio URL
        blog = profile.get('blog') or ''
        portfolio: Optional[str] = blog.strip() if blog.strip() else None
        # Ensure blog URL has a scheme (GitHub sometimes stores bare domains)
        if portfolio and not portfolio.startswith(('http://', 'https://')):
            portfolio = f'https://{portfolio}'

        # Company - strip leading '@' that GitHub uses for org links
        company_raw = profile.get('company') or ''
        company = company_raw.strip().lstrip('@').strip()

        # Build experience entry from current company if available
        experience: List[dict] = []
        if company:
            experience.append({
                'company': company,
                'title': None,
                'start': None,
                'end': None,
                'summary': f'Current company from GitHub profile ({username})',
            })

        return RawCandidate(
            source_id=self.SOURCE_ID,
            full_name=self._clean(profile.get('name')),
            emails=emails,
            location_city=city,
            location_region=region,
            github_url=profile.get('html_url') or f'https://github.com/{username}',
            portfolio_url=portfolio,
            headline=self._clean(profile.get('bio')),
            skills=skills,
            experience=experience,
            raw_data={
                'username': username,
                'profile': profile,
                'repo_count': len(repos),
                'top_languages': aggregated_languages,
            },
        )

    @staticmethod
    def _parse_location(location_str: str) -> Tuple[Optional[str], Optional[str]]:
        """Split a GitHub location string into (city, region).

        GitHub location is free-text, so this is best-effort.
        Examples: "San Francisco, CA", "London", "Berlin, Germany"
        """
        if not location_str or not location_str.strip():
            return None, None
        if ',' in location_str:
            parts = [p.strip() for p in location_str.split(',', 1)]
            return parts[0] or None, parts[1] or None
        return location_str.strip(), None

    @staticmethod
    def _languages_to_skills(aggregated: Dict[str, int]) -> List[str]:
        """Convert language byte counts to a ranked list of skill names.

        We rank by total bytes written and return all languages.
        Minor languages are still included because even a small amount of
        code shows familiarity.
        """
        if not aggregated:
            return []
        # Sort by bytes descending
        ranked = sorted(aggregated.items(), key=lambda kv: kv[1], reverse=True)
        return [lang for lang, _bytes in ranked]

    @staticmethod
    def _clean(val: Any) -> Optional[str]:
        """Return stripped string or None."""
        if val and isinstance(val, str) and val.strip():
            return val.strip()
        return None
