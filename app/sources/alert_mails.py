"""Jobs from the job-alert emails LinkedIn, Naukri, Hirist, Instahyre and others send you.

These sites don't let bots read their pages, but they email you new jobs that match the alerts
you set up there. The bot reads those emails in your Gmail (read-only, nothing is marked read),
turns each job card into a job with its Apply link, and keeps nothing else from the mail.

Each site's job links are recognised by their address (tracking redirects are unwrapped), and
the card around a link gives the title, company, place, experience and salary.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import unquote

from bs4 import BeautifulSoup, Tag

from app.db.repositories import StateRepository
from app.models.job import CARD_SOURCE, ApplyLink, Job
from app.services.mail_reader import MailReader
from app.sources.base import in_or_open_to_india, names_india_place

logger = logging.getLogger(__name__)

LAST_UID_KEY = "alert_mails_last_uid"
UIDVALIDITY_KEY = "alert_mails_uidvalidity"
CARD_TEXT_LIMIT = 400  # a "card" bigger than this has grown into the rest of the email
MAX_CLIMB = 12

_HOST = r"(?:[a-z0-9-]+\.)*"


@dataclass(frozen=True)
class Platform:
    key: str
    label: str
    link: re.Pattern[str]  # a job link on this site; group "id" is the job's id there
    page: str = ""  # the job page built from its id; "" keeps the matched link without tracking
    india_only: bool = True  # an Indian job site: its jobs are in India, whatever the town is called


PLATFORMS = (
    Platform("linkedin", "LinkedIn",
             re.compile(rf"{_HOST}linkedin\.com/(?:comm/)?jobs/view/(?:[a-z0-9%-]*?-)?(?P<id>\d{{6,}})", re.I),
             "https://www.linkedin.com/jobs/view/{id}/", india_only=False),
    Platform("naukri", "Naukri",
             re.compile(rf"{_HOST}naukri\.com/(?:jd/)?job-listings-[a-z0-9-]*?-(?P<id>\d{{9,15}})(?![0-9])", re.I)),
    Platform("hirist", "Hirist",
             re.compile(rf"{_HOST}hirist\.(?:com|tech)/j/[a-z0-9-]*?-(?P<id>\d{{4,12}})(?:\.html)?(?![0-9])", re.I)),
    Platform("instahyre", "Instahyre",
             re.compile(rf"{_HOST}instahyre\.com/job-(?P<id>\d{{3,}})(?:-[a-z0-9-]*)?/?", re.I)),
    Platform("iimjobs", "iimjobs",
             re.compile(rf"{_HOST}iimjobs\.com/j/[a-z0-9-]*?-(?P<id>\d{{4,}})(?:\.html)?(?![0-9])", re.I)),
    Platform("foundit", "foundit",
             re.compile(rf"{_HOST}foundit\.in/job/[a-z0-9-]*?-(?P<id>\d{{5,}})(?![0-9])", re.I)),
    Platform("cutshort", "Cutshort",
             re.compile(rf"{_HOST}cutshort\.io/job/[a-z0-9-]*?-(?P<id>[a-z0-9]{{6,}})(?![a-z0-9])", re.I)),
    Platform("wellfound", "Wellfound",
             re.compile(rf"{_HOST}wellfound\.com/jobs/(?P<id>\d{{4,}})(?:-[a-z0-9-]*)?", re.I), india_only=False),
    Platform("indeed", "Indeed",
             re.compile(rf"{_HOST}indeed\.com/(?:rc/clk|viewjob|m/viewjob|pagead/clk)[^\s\"'<>]*?[?&]jk=(?P<id>[0-9a-f]{{12,20}})", re.I),
             "https://in.indeed.com/viewjob?jk={id}", india_only=False),
    Platform("glassdoor", "Glassdoor",
             re.compile(rf"{_HOST}glassdoor\.(?:com|co\.in)/[^\s\"'<>?]*\?(?:[^\s\"'<>]*?&)?jl=(?P<id>\d{{6,}})", re.I),
             india_only=False),
)

# Gmail search for the emails worth reading. LinkedIn sends many other emails, so only its job senders.
ALERT_SENDERS = (
    "jobalerts-noreply@linkedin.com", "jobs-listings@linkedin.com", "jobs-noreply@linkedin.com",
    "naukri.com", "hirist.com", "hirist.tech", "instahyre.com", "iimjobs.com", "foundit.in", "monsterindia.com",
    "cutshort.io", "wellfound.com", "indeed.com", "glassdoor.com", "glassdoor.co.in",
)
PLATFORM_NAMES = ("LinkedIn", "Naukri", "Hirist", "Instahyre", "iimjobs", "foundit", "Cutshort", "Wellfound",
                  "Indeed", "Glassdoor")

_SEPARATORS = re.compile(r"\s*[·•|｜]\s*")
_NOISE = re.compile(
    r"^(?:apply(?: now)?|easy apply|quick apply|view(?: job| details| all(?: jobs)?)?|see (?:job|more|all)|save|"
    r"saved|new|hot|urgent|promoted|actively (?:recruiting|hiring)|(?:be an )?early applicant|top applicant|"
    r"verified|reviews?|\(?\d+(?:\.\d)?\s*(?:★|stars?)?\)?|\(?[\d,]+\+?\s*reviews?\)?|"
    r"\d+\s*(?:connections?|alumni|applicants?|school alumni)\b.*|.*\bago\b|posted .*|just posted|today|"
    r"recently posted|match(?:es)? your .*|.*\byour profile\b.*|you(?:'| a)re .*|share|report|"
    r"full[- ]?time|part[- ]?time|contract(?:ual)?|internship|permanent|temporary|freelance)$",
    re.I,
)
_EXPERIENCE = re.compile(r"\b\d{1,2}\s*(?:-|–|to)\s*\d{1,2}\s*\+?\s*(?:yrs?|years?)\b|\b\d{1,2}\s*\+?\s*(?:yrs?|years?)\b", re.I)
_SLUG_EXPERIENCE = re.compile(r"-(\d{1,2})-to-(\d{1,2})-years?(?![a-z])", re.I)
_SALARY = re.compile(r"₹|\binr\b|\blpa\b|\blakhs?\b|\blacs?\b|\bper (?:annum|month)\b|\$\s?\d|\bctc\b", re.I)
_PLACE_WORDS = re.compile(r"\b(?:remote|work from home|wfh|hybrid|on-?site|multiple locations|anywhere)\b", re.I)
_REMOTE = re.compile(r"\b(?:remote|work from home|wfh)\b", re.I)
_PARENTHESES = re.compile(r"\s*\([^)]*\)?")
# Skills that job links often carry: hirist.com/j/xneeti-full-stack-developer-node-jsreact-js-1688455
_LINK_SKILLS = {
    "mern": "MERN", "mean": "MEAN", "node js": "Node.js", "nodejs": "Node.js", "react js": "React.js",
    "reactjs": "React.js", "react": "React.js", "next js": "Next.js", "nextjs": "Next.js", "vue js": "Vue.js",
    "angular": "Angular", "python": "Python", "django": "Django", "flask": "Flask", "fastapi": "FastAPI",
    "java": "Java", "spring boot": "Spring Boot", "typescript": "TypeScript", "javascript": "JavaScript",
    "golang": "Go", "mongodb": "MongoDB", "express": "Express", "postgresql": "PostgreSQL", "mysql": "MySQL",
    "aws": "AWS", "docker": "Docker", "kubernetes": "Kubernetes", "php": "PHP", "laravel": "Laravel",
    "flutter": "Flutter", "android": "Android", "ios": "iOS", "devops": "DevOps", "graphql": "GraphQL",
}
_LINK_SKILL = re.compile(rf"\b({'|'.join(sorted((re.escape(k) for k in _LINK_SKILLS), key=len, reverse=True))})\b")
# Slugs glue skills together ("javareact", "pythontypescript", "jsreact"): split before a known one.
_GLUED = re.compile(r"(?<=[a-z])(?=(?:react|node|python|typescript|angular|vue|next|mongodb|django|golang)(?![a-z]))")


def _job_link(href: str) -> tuple[Platform, str, str] | None:
    """(site, job id, clean job URL) for a job link, also inside tracking redirects."""
    text = href.strip()
    for _ in range(3):  # tracking links can wrap the real one, encoded once or twice
        for platform in PLATFORMS:
            match = platform.link.search(text)
            if match:
                job_id = match.group("id")
                url = platform.page.format(id=job_id) if platform.page else f"https://{match.group(0)}"
                return platform, job_id, url
        decoded = unquote(text)
        if decoded == text:
            return None
        text = decoded
    return None


def _card(anchor: Tag, key: tuple[str, str], keys: dict[int, tuple[str, str]]) -> Tag:
    """The biggest block around this job's link that holds no other job and stays card-sized."""
    card = anchor
    node = anchor
    for _ in range(MAX_CLIMB):
        parent = node.parent
        if not isinstance(parent, Tag) or parent.name in ("body", "html", "[document]"):
            break
        if any(keys.get(id(a), key) != key for a in parent.find_all("a", href=True)):
            break
        if len(parent.get_text(" ", strip=True)) > CARD_TEXT_LIMIT:
            break
        card = node = parent
    return card


def _clean_place(text: str) -> str:
    place = _PARENTHESES.sub("", text).replace("…", "").replace("...", "").strip(" ,.-")
    return " ".join(place.split())


def link_skills(url: str) -> list[str]:
    """Skills named in a job link's slug, e.g. ['Node.js', 'React.js']."""
    slug = unquote(url.rstrip("/").rsplit("/", 1)[-1]).lower().split("?")[0]
    words = _GLUED.sub(" ", slug.replace("-", " ").replace("_", " "))
    return list(dict.fromkeys(_LINK_SKILLS[m.group(1)] for m in _LINK_SKILL.finditer(words)))


def _is_place(part: str) -> bool:
    return names_india_place(part) or bool(_PLACE_WORDS.search(part))


def _card_job(platform: Platform, job_id: str, url: str, lines: list[str], received_at: datetime) -> Job | None:
    lines = [" ".join(line.split()) for line in lines]
    lines = [line for line in lines if line and not _NOISE.match(line)]
    if not lines:
        return None
    title, rest = lines[0], lines[1:]
    title = _SEPARATORS.split(title)[0].strip()
    if len(title) < 3 or len(title) > 150:
        return None

    company = location = salary = ""
    experience: list[str] = []
    for line in rest:
        for part in _SEPARATORS.split(line):
            part = part.strip()
            if not part or _NOISE.match(part):
                continue
            if _EXPERIENCE.search(part) and len(part) <= 30:
                experience.append(part)
            elif _SALARY.search(part):
                salary = salary or part
            elif _is_place(part) and not location:
                location = part
            elif not company and len(part) <= 80:
                company = part.replace("…", "").removesuffix("...").strip()
            elif company and not location and len(part) <= 60:
                location = part  # "Acme · Singapore": the part after the company is where the job is
    if not experience and (slug := _SLUG_EXPERIENCE.search(url)):
        experience.append(f"{slug.group(1)}-{slug.group(2)} years")

    is_remote = bool(_REMOTE.search(location))
    place = _clean_place(location)
    if (place and not platform.india_only
            and not (in_or_open_to_india(place, is_remote) or is_remote or _PLACE_WORDS.search(place))):
        return None  # LinkedIn & co. also list jobs abroad: "Acme · Singapore"
    details = [part for part in (company, place, *experience, salary) if part]
    return Job(
        source=CARD_SOURCE,
        source_id=f"{platform.key}-{job_id}",
        title=title,
        company=company,
        location=place or "India",
        is_remote=is_remote,
        salary_text=salary or None,
        description=" · ".join(details),
        url=url,
        tags=link_skills(url),
        publisher=platform.label,
        apply_links=[ApplyLink(publisher=platform.label, url=url)],
        posted_at=received_at,
    )


def parse_alert_mail(html: str, received_at: datetime) -> list[Job]:
    """Every job card in a job-alert email, in the email's order."""
    soup = BeautifulSoup(html, "html.parser")
    found: dict[tuple[str, str], tuple[Platform, str, Tag]] = {}
    keys: dict[int, tuple[str, str]] = {}
    for anchor in soup.find_all("a", href=True):
        link = _job_link(anchor["href"])
        if link is None:
            continue
        platform, job_id, url = link
        key = (platform.key, job_id)
        keys[id(anchor)] = key
        found.setdefault(key, (platform, url, anchor))

    jobs: list[Job] = []
    for key, (platform, url, anchor) in found.items():
        card = _card(anchor, key, keys)
        lines = card.get_text("\n", strip=True).split("\n")
        job = _card_job(platform, key[1], url, lines, received_at)
        if job is not None:
            jobs.append(job)
    return jobs


class AlertMailSource:
    """New jobs from the job-alert emails in your Gmail."""

    name = CARD_SOURCE
    label = "Job-alert emails"
    max_age_hours = 72  # an alert lists jobs from the last day or two; the email's time is the job's time

    def __init__(self, reader: MailReader, state: StateRepository) -> None:
        self._reader = reader
        self._state = state

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]:
        last_uid = await self._state.get(LAST_UID_KEY)
        validity = await self._state.get(UIDVALIDITY_KEY)
        result = await self._reader.fetch_alert_mails(
            last_uid if isinstance(last_uid, int) else None,
            validity if isinstance(validity, int) else None,
            ALERT_SENDERS,
        )
        jobs: list[Job] = []
        for mail in result.mails:
            try:
                jobs.extend(parse_alert_mail(mail.html, mail.received_at))
            except Exception:  # one odd email must not stop the rest
                logger.warning("Could not read the jobs in alert mail UID %s", mail.uid, exc_info=True)
        await self._state.set(UIDVALIDITY_KEY, result.uidvalidity)
        await self._state.set(LAST_UID_KEY, result.last_uid)
        # Counts only: never senders, subjects or job details from your mail.
        logger.info("Job-alert emails: %d jobs from %d emails", len(jobs), len(result.mails))
        return jobs
