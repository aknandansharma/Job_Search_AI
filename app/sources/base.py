"""JobSource interface plus helpers shared by every source (section 10.3)."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx
from bs4 import BeautifulSoup
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from app.models.job import Job, city_of

logger = logging.getLogger(__name__)

USER_AGENT = "JobSearchAI/1.0 (personal job-alert bot)"
HTTP_TIMEOUT = httpx.Timeout(25.0, connect=10.0)

# A remote job is kept only if its allowed region includes India.
_OPEN_TO_INDIA = re.compile(r"\b(worldwide|anywhere|global|globally|asia|apac|apj|india)\b", re.IGNORECASE)
_INDIA_PLACES = re.compile(
    r"\b(india|bengaluru|bangalore|mumbai|navi mumbai|pune|hyderabad|gurgaon|gurugram|noida|delhi|new delhi|"
    r"chennai|kolkata|ahmedabad|jaipur|kochi|chandigarh|indore|coimbatore|thiruvananthapuram|trivandrum|"
    r"mysuru|mysore|bhubaneswar|nagpur|lucknow|vadodara|surat|goa|ncr|visakhapatnam|vizag|vijayawada|"
    r"warangal|tirupati|bareilly|kanpur|varanasi|prayagraj|allahabad|agra|meerut|ghaziabad|faridabad|"
    r"greater noida|mohali|ludhiana|amritsar|jalandhar|dehradun|shimla|jammu|srinagar|bhopal|gwalior|"
    r"jabalpur|raipur|ranchi|patna|guwahati|siliguri|durgapur|cuttack|thane|nashik|aurangabad|kolhapur|"
    r"gandhinagar|rajkot|jodhpur|udaipur|mangalore|mangaluru|hubli|belgaum|belagavi|madurai|trichy|"
    r"tiruchirappalli|salem|vellore|kozhikode|calicut|thrissur|puducherry|pondicherry|manipal)\b",
    re.IGNORECASE,
)

# Tech roles: the titles a software / data / infra / QA person applies to. Sales, HR and finance
# titles are excluded even when they mention a tech word ("Sales Engineer", "Tech Recruiter").
_TECH_TITLE = re.compile(
    r"\b(engineer(?:ing)?|engg|developer|development|programmer|coder|sde|swe|sdet|software|front[- ]?end|"
    r"back[- ]?end|full[- ]?stack|mern|mean|devops|devsecops|sre|site reliability|data|machine learning|ml|ai|"
    r"llm|genai|nlp|computer vision|android|ios|mobile|flutter|react(?:\.?js)?|node(?:\.?js)?|angular|vue|"
    r"java|python|golang|\.net|dotnet|php|ruby|rails|rust|scala|kotlin|swift|qa|quality assurance|tester|"
    r"testing|automation|cloud|aws|azure|gcp|platform|infrastructure|infra|security|cyber|architect|"
    r"tech(?:nical)? lead|cto|web|database|dba|etl|salesforce developer|embedded|firmware|blockchain|"
    r"solidity|game developer|unity|ui developer|analytics engineer|bi developer|it support engineer)\b",
    re.IGNORECASE,
)
_NOT_TECH_TITLE = re.compile(
    r"\b(sales|account (?:executive|manager|director)|recruit(?:er|ing|ment)|talent acquisition|marketing|"
    r"human resources|hrbp|finance|accountant|legal|counsel|paralegal|business development|bdr|sdr|"
    r"customer success manager|office manager|executive assistant|copywriter|content writer|instructor|"
    r"trainer|teacher|faculty|tutor|professor|lecturer|real estate|telecaller|tele-?sales)\b",
    re.IGNORECASE,
)

__all__ = ["Job", "JobSource", "SourceSkipped", "get_json", "html_to_text", "is_tech_title", "parse_datetime",
           "post_json"]


def is_tech_title(title: str) -> bool:
    """True for software, data, infra and QA roles; False for sales, HR, finance and the like."""
    return bool(_TECH_TITLE.search(title)) and not _NOT_TECH_TITLE.search(title)


class JobSource(Protocol):
    name: str  # stored in jobs.source, e.g. "adzuna"
    label: str  # shown in Telegram, e.g. "Adzuna"
    max_age_hours: int  # how old a job from this source may be

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]: ...


class SourceSkipped(Exception):
    """The source was deliberately not queried (missing key, rate rule). The message is shown to the user."""


class _RetryableStatus(Exception):
    def __init__(self, response: httpx.Response) -> None:
        super().__init__(f"HTTP {response.status_code}")
        self.response = response


def _is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, (_RetryableStatus, httpx.TimeoutException, httpx.TransportError))


async def get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    attempts: int = 3,
) -> Any:
    """GET JSON with a timeout and backoff on 429, 5xx and network errors."""
    return await _request_json(client, "GET", url, params=params, headers=headers, attempts=attempts)


async def post_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    body: dict[str, Any],
    headers: dict[str, str] | None = None,
    attempts: int = 3,
) -> Any:
    """POST a JSON body and read JSON back, with the same timeout and backoff as get_json."""
    return await _request_json(client, "POST", url, json=body, headers=headers, attempts=attempts)


async def _request_json(client: httpx.AsyncClient, method: str, url: str, *, attempts: int, **kwargs: Any) -> Any:
    try:
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_is_retryable),
            wait=wait_exponential(multiplier=2, min=2, max=20),
            stop=stop_after_attempt(attempts),
            reraise=True,
        ):
            with attempt:
                response = await client.request(method, url, **kwargs)
                if response.status_code == 429 or response.status_code >= 500:
                    raise _RetryableStatus(response)
                response.raise_for_status()
                return response.json()
    except _RetryableStatus as exc:
        exc.response.raise_for_status()  # surface as a normal HTTPStatusError
    raise RuntimeError("unreachable")  # pragma: no cover


def html_to_text(html: str | None, limit: int | None = None) -> str:
    if not html:
        return ""
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] if limit else text


def parse_datetime(value: Any) -> datetime | None:
    """ISO strings (with or without zone) and Unix epochs -> aware UTC datetime."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
            return datetime.fromtimestamp(int(value), UTC)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def to_float(value: Any) -> float | None:
    """Numbers from APIs; 0, blanks and junk mean 'not given'."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def split_locations(locations: list[str]) -> list[str]:
    """Cities from the profile, without 'Remote' and without the country part."""
    cities: list[str] = []
    for location in locations:
        city = city_of(location)
        if city and city.casefold() != "remote" and city.casefold() not in {c.casefold() for c in cities}:
            cities.append(city)
    return cities


def remote_region_ok(location: str) -> bool:
    """True if a remote job's allowed region includes India (or none is stated)."""
    return not location.strip() or bool(_OPEN_TO_INDIA.search(location))


def names_india_place(text: str) -> bool:
    return bool(_INDIA_PLACES.search(text))


def trim_to_places(text: str) -> str:
    """'Hyderabad For more information' -> 'Hyderabad': cut after the last place named (or remote/India)."""
    ends = [m.end() for m in _INDIA_PLACES.finditer(text)]
    ends += [m.end() for m in re.finditer(r"\b(?:india|remote|hybrid)\b", text, re.IGNORECASE)]
    return text[: max(ends)].strip(" ,-") if ends else text


def find_india_place(text: str) -> str | None:
    """The first Indian city or region named in the text, as written there."""
    match = _INDIA_PLACES.search(text)
    return match.group(0) if match else None


def in_or_open_to_india(location: str, is_remote: bool) -> bool:
    """For global companies: an office in India, or remote with India/APAC/worldwide allowed."""
    if _INDIA_PLACES.search(location):
        return True
    return is_remote and bool(_OPEN_TO_INDIA.search(location))


def describe_error(exc: BaseException) -> str:
    """A short, secret-free reason (URLs can carry API keys, so never include them)."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        hint = " (check the API key)" if code in (401, 403) else ""
        return f"HTTP {code}{hint}"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.TransportError):
        return "network error"
    if isinstance(exc, ValueError):
        return "unexpected response"
    return type(exc).__name__
