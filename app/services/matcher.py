"""Match score 0-100 without AI (section 10.4).

score = 60 x (matched_skills / min(len(skills), 10))
      + 25 x (title contains a primary role ? 1 : best share of a role's words in the title)
      + 15 x (job's experience range fits min_exp-max_exp, or it isn't mentioned)

A job from a job-alert email is only a card (title, company, place, experience), so its skills
can't be counted against the full list. A card is scored on what it shows:

score = 60 x (title contains a role, or names one of your skills ? 1 : (share of a role's words)²;
             0 for a non-tech title)
      + 25 x (skills named on the card / 2, at most 1)
      + 15 x (experience fits, or isn't mentioned)

Squaring a partial title match keeps "Java Developer" (half of "Node.js Developer") out, while
"Full Stack Software Engineer" (most of "Full Stack Developer") still gets in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from app.models.job import Job
from app.models.profile import Profile
from app.sources.base import is_tech_title

SKILL_WEIGHT, TITLE_WEIGHT, EXPERIENCE_WEIGHT = 60, 25, 15
SKILL_CAP = 10
CARD_TITLE_WEIGHT, CARD_SKILL_WEIGHT, CARD_SKILL_CAP = 60, 25, 2
MAX_PLAUSIBLE_YEARS = 40

_DOT_JS = re.compile(r"\b([a-z0-9]+)\.js\b")
# A stack name in a post means its parts: a "MERN Developer" job asks for Node.js and React.
_STACKS = {
    "mern": "MongoDB Express React Node.js",
    "mean": "MongoDB Express Angular Node.js",
    "mevn": "MongoDB Express Vue Node.js",
    "pern": "PostgreSQL Express React Node.js",
}
_STACK = re.compile(rf"\b({'|'.join(_STACKS)})\b", re.IGNORECASE)
_WORD = re.compile(r"[a-z0-9+#]+")
_STOPWORDS = {"and", "or", "the", "of", "a", "an", "in", "for", "with", "to", "at", "sr", "jr"}
# "React.js" also matches "React"; other *.js bases ("next", "express") are ordinary words, so they don't.
_SAFE_JS_BASES = {"react", "node", "angular", "vue", "svelte", "ember", "backbone"}

_YEARS = r"(?:years?|yrs?)"
_EXPERIENCE_PATTERNS = [
    re.compile(rf"(\d{{1,2}})\s*(?:-|–|—|to)\s*(\d{{1,2}})\s*\+?\s*{_YEARS}"),  # 2-4 years, 3 to 5 yrs
    re.compile(rf"(\d{{1,2}})\s*\+\s*{_YEARS}"),  # 3+ years
    re.compile(rf"(?:minimum|min\.?|at least|over)\s*(?:of\s*)?(\d{{1,2}})\s*{_YEARS}"),  # at least 2 years
    re.compile(rf"(\d{{1,2}})\s*{_YEARS}\s*(?:of\s*)?(?:\w+\s*){{0,3}}(?:experience|exp\b)"),  # 5 years of experience
]


@dataclass(frozen=True)
class Match:
    score: int
    matched_skills: list[str]


def expand_stacks(text: str) -> str:
    """'MERN Developer' -> 'MERN (MongoDB Express React Node.js) Developer'."""
    return _STACK.sub(lambda m: f"{m.group(0)} ({_STACKS[m.group(1).lower()]})", text)


def canonical(text: str) -> str:
    """Lowercase and join 'node.js' -> 'nodejs' so spelling variants compare equal."""
    return _DOT_JS.sub(r"\1js", text.lower())


@lru_cache(maxsize=512)
def _skill_pattern(skill: str) -> re.Pattern[str]:
    base = canonical(skill.strip())
    variants = {base}
    if base.endswith("js") and base[:-2] in _SAFE_JS_BASES:
        variants.add(base[:-2])
    elif not base.endswith("js"):
        variants.add(base + "js")
    alternatives = "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{alternatives})(?![a-z0-9+#])")


def matched_skills(skills: list[str], text: str) -> list[str]:
    haystack = canonical(text)
    return [skill for skill in skills if skill.strip() and _skill_pattern(skill).search(haystack)]


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(canonical(text)) if w not in _STOPWORDS}


def title_match(roles: list[str], title: str) -> float:
    """1.0 if the title contains a role; otherwise the best share of a role's words found in the title."""
    title_c = canonical(title)
    title_words = _words(title)
    best = 0.0
    for role in roles:
        role_c = canonical(role).strip()
        if role_c and re.search(rf"(?<![a-z0-9]){re.escape(role_c)}(?![a-z0-9])", title_c):
            return 1.0
        role_words = _words(role)
        if role_words:
            best = max(best, len(role_words & title_words) / len(role_words))
    return best


def required_experience(text: str) -> tuple[int, int | None] | None:
    """The first experience requirement in the text, e.g. (2, 4) or (3, None) for '3+ years'."""
    haystack = canonical(text)
    found: list[tuple[int, tuple[int, int | None]]] = []
    for pattern in _EXPERIENCE_PATTERNS:
        match = pattern.search(haystack)
        if not match:
            continue
        low = int(match.group(1))
        high = int(match.group(2)) if match.lastindex and match.lastindex >= 2 else None
        if low > MAX_PLAUSIBLE_YEARS or (high is not None and (high > MAX_PLAUSIBLE_YEARS or high < low)):
            continue
        found.append((match.start(), (low, high)))
    return min(found)[1] if found else None


def experience_fits(job_range: tuple[int, int | None] | None, min_exp: int | None, max_exp: int | None) -> bool:
    if job_range is None or min_exp is None or max_exp is None:
        return True  # not mentioned counts as a fit
    low, high = job_range
    return low <= max_exp and (high is None or high >= min_exp)


def score_job(job: Job, profile: Profile) -> Match:
    text = expand_stacks(" ".join((job.title, job.description, " ".join(job.tags))))
    skills = matched_skills(profile.skills, text)
    if job.is_card:
        return _score_card(job, profile, text, skills)
    skill_part = min(len(skills) / min(len(profile.skills), SKILL_CAP), 1.0) if profile.skills else 0.0
    title_part = title_match(profile.primary_roles, job.title)
    experience_part = 1.0 if experience_fits(required_experience(text), profile.min_exp, profile.max_exp) else 0.0
    score = SKILL_WEIGHT * skill_part + TITLE_WEIGHT * title_part + EXPERIENCE_WEIGHT * experience_part
    return Match(score=round(score), matched_skills=skills)


def _score_card(job: Job, profile: Profile, text: str, skills: list[str]) -> Match:
    title_part = title_match(profile.primary_roles, job.title)
    if not is_tech_title(job.title):
        title_part = 0.0  # "Software Development Instructor", "Real Estate Agent"
    elif title_part < 1.0 and not matched_skills(profile.skills, expand_stacks(job.title)):
        title_part = title_part**2
    else:
        title_part = 1.0
    skill_part = min(len(skills) / CARD_SKILL_CAP, 1.0)
    experience_part = 1.0 if experience_fits(required_experience(text), profile.min_exp, profile.max_exp) else 0.0
    score = CARD_TITLE_WEIGHT * title_part + CARD_SKILL_WEIGHT * skill_part + EXPERIENCE_WEIGHT * experience_part
    return Match(score=round(score), matched_skills=skills)
