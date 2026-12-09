"""'We're hiring' posts: found on LinkedIn by web search (Tavily), or pasted into the chat by you.

No LinkedIn login and no scraping: Tavily is a search engine, and LinkedIn makes many posts public
(linkedin.com/posts/...). Its free plan has 1,000 searches a month, so the bot asks about ONE of
your roles per search, in turn, within a monthly and a daily budget spread over the waking day.

A post is free text, so the role, company and place are read from it with patterns ("Siemens is
hiring a Full Stack Developer", "Role: SDE-2", "Location: Pune"). A post's time comes from its
LinkedIn id, which holds the moment it was published, so "posted 3 hours ago" is exact.
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from app.db.repositories import StateRepository
from app.models.job import PASTED_SOURCE, POST_SOURCE, ApplyLink, Job
from app.sources.base import SourceSkipped, find_india_place, is_tech_title, post_json, trim_to_places

logger = logging.getLogger(__name__)

API_URL = "https://api.tavily.com/search"
MONTH_COUNTER = "tavily_calls_month"
DAY_COUNTER = "tavily_calls_day"
ROTATION_KEY = "tavily_next_role"
LAST_CALL_KEY = "tavily_last_call"
WAKING_DAY = timedelta(hours=16)
MAX_RESULTS = 20
POST_TITLE = "Job from a post"  # when a pasted post names no role
EXCERPT_LIMIT = 220

_ACTIVITY = re.compile(r"(?:activity|ugcPost|share)[-:](\d{18,20})")
_POST_URL = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/(?:posts/|feed/update/|embed/feed/update/)[^\s)>\]]+", re.I)
_ANY_URL = re.compile(r"https?://[^\s)>\]]+", re.I)

_HIRING = re.compile(
    r"\b(hiring|we(?:'| a)re looking for|looking for|job openings?|openings? for|vacanc(?:y|ies)|join our team|"
    r"apply now|send (?:your )?(?:cv|resume)|share (?:your )?(?:cv|resume)|walk-?in)\b",
    re.I,
)
_JOB_SEEKER = re.compile(r"#?open ?to ?work\b|\bhire me\b|\bseeking (?:a |new )?(?:job|role|opportunit)", re.I)
_ROLE_WORDS = (
    r"(?:developer|engineer|sde(?:[- ]?(?:i{1,3}|\d))?|swe|architect|programmer|tech lead|team lead|intern|"
    r"analyst|scientist|tester|qa|devops|sre|consultant)"
)
_ROLE_CHARS = r"[A-Za-z0-9.+#/&()\- –]"
_ROLE_PATTERNS = (
    # "Role: Full Stack Developer", "Position - SDE 2"
    re.compile(r"\b(?:position|role|job title|designation|opening)\s*[:\-–]\s*([^\n|•,;]{3,70})", re.I),
    # "Siemens is hiring a Full Stack Developer", "WE ARE HIRING | Node.js + React Developer"
    re.compile(rf"\bhiring\s*(?:[:|\-–!]+\s*)?(?:for\s+)?(?:an?\s+|the\s+|\d+\s+)?({_ROLE_CHARS}{{2,60}}?{_ROLE_WORDS}s?)\b", re.I),
    # "We are looking for skilled Full Stack Engineers"
    re.compile(rf"\blooking for\s+(?:an?\s+)?(?:(?:skilled|talented|experienced|passionate|strong)\s+)*"
               rf"({_ROLE_CHARS}{{2,60}}?{_ROLE_WORDS}s?)\b", re.I),
)
_COMPANY_PATTERNS = (
    re.compile(r"\b(?:company|organi[sz]ation|client|employer)\s*[:\-–]\s*([^\n|•,;]{2,50})", re.I),
    re.compile(r"([A-Za-z][\w&.'’\-]*(?:\s+[A-Za-z&][\w&.'’\-]*){0,3})\s+(?:is|are)\s+hiring", re.I),
)
_NOT_A_COMPANY = re.compile(r"^(?:we|we all|our team|i|they|who|everyone|it|this|team|company|now|also|still)$", re.I)
_LOCATION = re.compile(r"\b(?:location|place|based in|office)\s*[:\-–]\s*([^\n|•;]{2,60})", re.I)
_REMOTE = re.compile(r"\b(?:remote|work from home|wfh)\b", re.I)
_INDIA = re.compile(r"\b(?:india|pan[- ]india)\b", re.I)
# Posts list fields on one line ("Position: SDE -Location: Pune 📍 Salary: ..."): a value ends where the next
# label, an emoji, a separator or a sentence end begins.
_NEXT_LABEL = re.compile(
    r"\s*[-–•|*>]*\s*\b(?:position|role|job title|designation|openings?|company|organi[sz]ation|client|employer|"
    r"location|place|experience|exp|salary|ctc|package|budget|skills?|tech stack|qualifications?|education|"
    r"eligibility|notice period|job type|work mode|mode|shift|e-?mail|mail|contact|apply|how to apply|"
    r"vacanc(?:y|ies)|joining)\s*[:\-–]",
    re.I,
)
_SENTENCE_END = re.compile(r"[.!?](?:\s|$)")
_ROLE_LEAD_IN = re.compile(
    r"^(?:(?:we(?:'| a)re\s+)?(?:looking|seeking|searching)\s+for|for|urgently|immediate(?:ly)?|"
    r"(?:an?|the|our)\b|(?:skilled|talented|experienced|passionate|strong|multiple|\d+\+?))\s+",
    re.I,
)


def clean_text(text: str) -> str:
    """LinkedIn bold/italic letters (𝗛𝗶𝗿𝗶𝗻𝗴) become plain ones; whitespace is collapsed."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def post_time(url: str) -> datetime | None:
    """When a LinkedIn post was published: its id's high bits are a Unix time in milliseconds."""
    match = _ACTIVITY.search(url)
    if not match:
        return None
    try:
        return datetime.fromtimestamp((int(match.group(1)) >> 22) / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def poster_name(url: str) -> str:
    """'linkedin.com/posts/pooja-sharma-a81046270_hiring-...' -> 'Pooja Sharma'."""
    match = re.search(r"/posts/([^/_?#]+)", url)
    if not match:
        return ""
    words = match.group(1).split("-")
    while words and (any(c.isdigit() for c in words[-1]) and len(words) > 1):
        words.pop()  # the profile's id suffix
    return " ".join(w.capitalize() for w in words if w)[:40]


def looks_like_hiring_post(text: str) -> bool:
    return bool(_HIRING.search(text)) and not _JOB_SEEKER.search(text)


def _field(value: str) -> str:
    """Cut a labelled value at the start of whatever follows it."""
    if match := _NEXT_LABEL.search(value):
        value = value[: match.start()]
    for index, char in enumerate(value):
        if char in "|•" or unicodedata.category(char) in ("So", "Sk", "Cs"):
            value = value[:index]
            break
    if match := _SENTENCE_END.search(value):
        value = value[: match.start()]
    return value


def _tidy(value: str) -> str:
    value = re.sub(r"[^\w)+#]+$", "", re.sub(r"^[^\w(]+", "", value.strip()))
    value = " ".join(value.split())
    if value.count("(") > value.count(")"):
        value += ")"
    if value.isupper() and len(value) > 4:  # "FULL STACK DEVELOPER" -> "Full Stack Developer"
        value = " ".join(w if len(w) <= 3 else w.capitalize() for w in value.split())
    return value


def find_role(text: str) -> str:
    for pattern in _ROLE_PATTERNS:
        for match in pattern.finditer(text):
            role = _tidy(_field(match.group(1)))
            while (stripped := _ROLE_LEAD_IN.sub("", role)) != role:
                role = stripped
            if 3 <= len(role) <= 70 and is_tech_title(role):
                return role
    return ""


def find_company(text: str) -> str:
    for pattern in _COMPANY_PATTERNS:
        for match in pattern.finditer(text):
            company = _tidy(_field(match.group(1)))
            company = re.sub(r"^(?:we at|at|team)\s+", "", company, flags=re.I)
            if company and not _NOT_A_COMPANY.match(company) and len(company) <= 50:
                return company
    return ""


def find_location(text: str) -> tuple[str, bool]:
    """(where, is remote): 'Location: Noida, UP' first, else the first Indian city named."""
    is_remote = bool(_REMOTE.search(text))
    match = _LOCATION.search(text)
    if match:
        place = _tidy(trim_to_places(_field(match.group(1))))
        if place:
            return place, is_remote or bool(_REMOTE.search(place))
    place = find_india_place(text)
    return (place.title() if place else ("Remote" if is_remote else "India")), is_remote


def post_to_job(text: str, url: str, posted_at: datetime, *, source: str, source_id: str,
                fallback_title: str = "", require_india: bool = True) -> Job | None:
    """A job from a hiring post's text, or None if it isn't one (a job seeker, no role, outside India)."""
    text = clean_text(text)
    if not looks_like_hiring_post(text):
        return None
    if require_india and not (_INDIA.search(text) or find_india_place(text)):
        return None
    title = find_role(text) or fallback_title
    if not title:
        return None
    location, is_remote = find_location(text)
    return Job(
        source=source,
        source_id=source_id,
        title=title,
        company=find_company(text),
        location=location,
        is_remote=is_remote,
        description=text,
        url=url,
        publisher="LinkedIn post" if source == POST_SOURCE else "",
        apply_links=[ApplyLink(publisher="LinkedIn post", url=url)] if source == POST_SOURCE else [],
        posted_at=posted_at,
    )


def excerpt(text: str, limit: int = EXCERPT_LIMIT) -> str:
    text = clean_text(text)
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def pasted_job(text: str, now: datetime | None = None) -> Job | None:
    """A job from a post you pasted. Its link, if any, is kept to open the post."""
    links = _POST_URL.findall(text) or _ANY_URL.findall(text)
    url = links[0].rstrip(".,") if links else ""
    digest = hashlib.sha1(clean_text(text).encode("utf-8")).hexdigest()[:20]
    job = post_to_job(text, url, now or datetime.now(UTC), source=PASTED_SOURCE, source_id=digest,
                      fallback_title=POST_TITLE, require_india=False)
    if job is not None and job.title == POST_TITLE and not job.apply_email:
        return None  # no role and no address: nothing here to apply to
    return job


class LinkedInPostsSource:
    """Recent LinkedIn hiring posts for your roles, via Tavily web search."""

    name = POST_SOURCE
    label = "LinkedIn posts"
    # Search engines index LinkedIn posts days after they're published (about 5 days on Tavily in
    # December 2026), and a hiring post usually stays open for a week or two. The card shows the age.
    max_age_hours = 7 * 24

    def __init__(self, client: httpx.AsyncClient, api_key: str, state: StateRepository, *,
                 monthly_limit: int = 900, daily_limit: int = 28, tz: ZoneInfo | None = None) -> None:
        self._client = client
        self._api_key = api_key.strip()
        self._state = state
        self._monthly_limit = monthly_limit
        self._daily_limit = daily_limit
        self._tz = tz or ZoneInfo("Asia/Kolkata")
        self._gap = WAKING_DAY / max(1, daily_limit)

    async def usage(self, now: datetime | None = None) -> tuple[int, int]:
        local = (now or datetime.now(UTC)).astimezone(self._tz)
        return (
            await self._state.get_daily(MONTH_COUNTER, local.strftime("%Y-%m")),
            await self._state.get_daily(DAY_COUNTER, local.date().isoformat()),
        )

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]:
        if not self._api_key:
            raise SourceSkipped("add a free TAVILY_API_KEY to .env to get LinkedIn hiring posts")
        if not roles:
            return []
        now = datetime.now(UTC)
        local = now.astimezone(self._tz)
        month, day = local.strftime("%Y-%m"), local.date().isoformat()
        used_month, used_day = await self.usage(now)
        if used_month >= self._monthly_limit:
            raise SourceSkipped(f"this month's free searches are used ({used_month}/{self._monthly_limit})")
        if used_day >= self._daily_limit:
            raise SourceSkipped(f"today's share of free searches is used ({used_day}/{self._daily_limit})")
        last = await self._state.get(LAST_CALL_KEY)
        if isinstance(last, datetime):
            last = last if last.tzinfo else last.replace(tzinfo=UTC)
            if (wait_until := last + self._gap) > now:
                at = wait_until.astimezone(self._tz).strftime("%H:%M")
                raise SourceSkipped(f"next search at {at} (the free plan is spread over the day)")

        index = int(await self._state.get(ROTATION_KEY, 0) or 0) % len(roles)
        role = roles[index]
        await self._state.increment_daily(MONTH_COUNTER, month)  # counted before the call, which may fail
        await self._state.increment_daily(DAY_COUNTER, day)
        await self._state.set(LAST_CALL_KEY, now)
        await self._state.set(ROTATION_KEY, (index + 1) % len(roles))
        body = {
            "query": f"site:linkedin.com/posts hiring {role} India",
            "search_depth": "basic",
            "max_results": MAX_RESULTS,
            "time_range": "week",
            "include_raw_content": "text",
        }
        try:
            data = await post_json(self._client, API_URL, body=body,
                                   headers={"Authorization": f"Bearer {self._api_key}"}, attempts=1)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (429, 432, 433):
                raise SourceSkipped("Tavily says the free plan's limit is reached; it resets monthly") from exc
            raise
        jobs: list[Job] = []
        for item in data.get("results") or []:
            job = self._to_job(item)
            if job is not None:
                jobs.append(job)
        logger.info("LinkedIn posts: %d hiring posts for %s (%d/%d searches this month)",
                    len(jobs), role, used_month + 1, self._monthly_limit)
        return jobs

    def _to_job(self, item: dict) -> Job | None:
        url = str(item.get("url") or "").split("?")[0]
        if not _POST_URL.match(url):
            return None
        posted_at = post_time(url)
        if posted_at is None:  # no id, no trustworthy date: skip rather than guess
            return None
        content, raw = str(item.get("content") or ""), str(item.get("raw_content") or "")
        text = raw if len(raw) > len(content) else content
        activity = _ACTIVITY.search(url)
        return post_to_job(text, url, posted_at, source=POST_SOURCE,
                           source_id=activity.group(1) if activity else hashlib.sha1(url.encode()).hexdigest()[:20])
