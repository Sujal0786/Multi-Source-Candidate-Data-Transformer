"""
Skill name canonicalizer - normalize synonyms to a single canonical form.

Why canonicalize?
    Candidates write 'ReactJS', 'React.js', 'react', and 'React' to mean the
    same thing. Without normalization, deduplication fails and skill frequency
    counts are wrong. The merger would treat 'JS' and 'JavaScript' as two
    separate skills, inflating the skill list and confusing downstream ML.

Design choices:
    - Lowercase-first: simplifies all comparisons and synonym lookups.
    - Explicit synonym map: more predictable than ML-based clustering.
      We can audit exactly what maps to what. New synonyms are a one-line fix.
    - Strip whitespace: 'machine learning' vs 'machine  learning'.
    - No stemming: 'testing' and 'test' are different skills in engineering.

The synonym map is intentionally conservative - we only map terms that are
UNAMBIGUOUSLY the same thing. 'ML' -> 'machine-learning' is safe because
in a tech resume context, ML always means machine learning. But 'Go' is
left alone because it could be the board game in a non-tech context
(though in this domain, we map 'GoLang' -> 'go').
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)


# --- Synonym mapping: variant -> canonical name ---
# Keys MUST be lowercase. The map is applied AFTER lowercasing input.
SKILL_SYNONYMS: dict[str, str] = {
    # JavaScript ecosystem
    "js": "javascript",
    "javascript": "javascript",
    "es6": "javascript",
    "es2015": "javascript",
    "ecmascript": "javascript",
    "ts": "typescript",
    "typescript": "typescript",
    "react.js": "react",
    "reactjs": "react",
    "react js": "react",
    "react native": "react-native",
    "node.js": "nodejs",
    "node": "nodejs",
    "nodejs": "nodejs",
    "express.js": "expressjs",
    "expressjs": "expressjs",
    "next.js": "nextjs",
    "nextjs": "nextjs",
    "vue.js": "vuejs",
    "vuejs": "vuejs",
    "angular.js": "angularjs",
    "angularjs": "angularjs",

    # Python ecosystem
    "python3": "python",
    "python 3": "python",
    "python2": "python",
    "py": "python",
    "django rest framework": "django-rest-framework",
    "drf": "django-rest-framework",
    "flask": "flask",

    # Systems languages
    "c++": "cpp",
    "c plus plus": "cpp",
    "cplusplus": "cpp",
    "c#": "csharp",
    "c sharp": "csharp",
    "csharp": "csharp",
    "golang": "go",
    "go lang": "go",
    "rust lang": "rust",
    "rustlang": "rust",

    # Databases
    "postgresql": "postgresql",
    "postgres": "postgresql",
    "psql": "postgresql",
    "mongo": "mongodb",
    "mongodb": "mongodb",
    "mysql": "mysql",
    "my sql": "mysql",
    "redis": "redis",
    "dynamodb": "dynamodb",
    "dynamo db": "dynamodb",
    "cassandra": "cassandra",
    "elasticsearch": "elasticsearch",
    "elastic search": "elasticsearch",
    "es": "elasticsearch",

    # Cloud & DevOps
    "aws": "aws",
    "amazon web services": "aws",
    "gcp": "gcp",
    "google cloud": "gcp",
    "google cloud platform": "gcp",
    "azure": "azure",
    "microsoft azure": "azure",
    "k8s": "kubernetes",
    "kubernetes": "kubernetes",
    "kube": "kubernetes",
    "docker": "docker",
    "terraform": "terraform",
    "tf": "terraform",
    "ci/cd": "ci-cd",
    "cicd": "ci-cd",
    "ci cd": "ci-cd",
    "jenkins": "jenkins",
    "github actions": "github-actions",
    "gh actions": "github-actions",

    # AI/ML
    "ml": "machine-learning",
    "machine learning": "machine-learning",
    "ai": "artificial-intelligence",
    "artificial intelligence": "artificial-intelligence",
    "dl": "deep-learning",
    "deep learning": "deep-learning",
    "nlp": "natural-language-processing",
    "natural language processing": "natural-language-processing",
    "computer vision": "computer-vision",
    "cv": "computer-vision",
    "pytorch": "pytorch",
    "py torch": "pytorch",
    "tensorflow": "tensorflow",
    "tensor flow": "tensorflow",
    "tf": "tensorflow",
    "scikit-learn": "scikit-learn",
    "sklearn": "scikit-learn",

    # Data
    "sql": "sql",
    "nosql": "nosql",
    "no sql": "nosql",
    "graphql": "graphql",
    "graph ql": "graphql",
    "rest api": "rest-api",
    "restful": "rest-api",
    "rest": "rest-api",
    "grpc": "grpc",
    "apache kafka": "kafka",
    "kafka": "kafka",
    "apache spark": "spark",
    "spark": "spark",
    "pandas": "pandas",
    "numpy": "numpy",

    # Other
    "html5": "html",
    "html": "html",
    "css3": "css",
    "css": "css",
    "sass": "sass",
    "scss": "sass",
    "tailwind": "tailwindcss",
    "tailwind css": "tailwindcss",
    "tailwindcss": "tailwindcss",
    "git": "git",
    "github": "github",
    "gitlab": "gitlab",
    "linux": "linux",
    "unix": "unix",
    "bash": "bash",
    "shell": "shell-scripting",
    "shell scripting": "shell-scripting",
    "agile": "agile",
    "scrum": "scrum",
    "jira": "jira",
}


def canonicalize_skill(raw_skill: str) -> str:
    """Canonicalize a single skill name.

    Processing pipeline:
    1. Strip whitespace
    2. Lowercase
    3. Collapse multiple spaces -> single space
    4. Look up in synonym map
    5. If not in map, return cleaned lowercase version

    Args:
        raw_skill: Raw skill string from any source.

    Returns:
        Canonical skill name (always lowercase, hyphenated for multi-word).

    Examples:
        >>> canonicalize_skill('React.js')
        'react'
        >>> canonicalize_skill('  Machine  Learning  ')
        'machine-learning'
        >>> canonicalize_skill('SomeUnknownSkill')
        'someunknownskill'
    """
    if not raw_skill or not isinstance(raw_skill, str):
        return ""

    # Step 1-3: Clean
    cleaned = raw_skill.strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)  # collapse whitespace

    # Step 4: Synonym lookup
    if cleaned in SKILL_SYNONYMS:
        return SKILL_SYNONYMS[cleaned]

    # Step 5: Not in synonym map - return cleaned version
    # Replace spaces with hyphens for consistency with canonical names
    return cleaned.replace(" ", "-")


def normalize_skills(raw_skills: list[str]) -> list[str]:
    """Normalize and deduplicate a list of skill names.

    Why deduplicate here?
    After canonicalization, 'React.js' and 'ReactJS' both become 'react'.
    Without dedup, the same skill appears multiple times in the profile.

    Order preservation:
    We keep the first-seen order because skill ordering on a resume is
    intentional - candidates list their strongest skills first.

    Args:
        raw_skills: List of raw skill strings from any source.

    Returns:
        Deduplicated list of canonical skill names, preserving first-seen order.
        Empty strings are filtered out.
    """
    seen: set[str] = set()
    result: list[str] = []

    for raw in raw_skills:
        canonical = canonicalize_skill(raw)
        if canonical and canonical not in seen:
            seen.add(canonical)
            result.append(canonical)

    return result
