"""JSearch: Google for Jobs results, i.e. posts from LinkedIn, Naukri, Indeed, Glassdoor and company sites.

No scraping and no login: JSearch is an API over Google's job search. The free RapidAPI plan has
200 requests a month, so the bot asks about ONE of your roles per run, in turn, and counts every
request against a monthly and a daily budget (JSEARCH_MONTHLY_LIMIT, JSEARCH_DAILY_LIMIT). The
daily share is spread over the waking day, so searches every 30 minutes don't use it all by 9 am.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.config import JSEARCH_DATE_WINDOWS
from app.db.repositories import StateRepository
from app.models.job import ApplyLink, Job
from app.sources.base import SourceSkipped, get_json, html_to_text, parse_datetime, to_float

logger = logging.getLogger(__name__)

API_URL = "https://jsearch.p.rapidapi.com/search"
API_HOST = "jsearch.p.rapidapi.com"
MONTH_COUNTER = "jsearch_calls_month"  # state counters: "<name>:<YYYY-MM>" and "<name>:<YYYY-MM-DD>"
DAY_COUNTER = "jsearch_calls_day"
ROTATION_KEY = "jsearch_next_role"
LAST_CALL_KEY = "jsearch_last_call"
WAKING_DAY = timedelta(hours=16)  # quiet hours are about 8; the daily share is spread over the rest
MAX_APPLY_LINKS = 4


def _http_url(value: Any) -> str | None:
    return value if isinstance(value, str) and value.startswith(("https://", "http://")) else None


class JSearchSource:
    name = "jsearch"
    label = "Google Jobs"

    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str,
        state: StateRepository,
        *,
        monthly_limit: int = 190,
        daily_limit: int = 6,
        queries_per_run: int = 1,
        date_posted: str = "3days",
        tz: ZoneInfo | None = None,
    ) -> None:
        self._client = client
        self._api_key = api_key.strip()
        self._state = state
        self._monthly_limit = monthly_limit
        self._daily_limit = daily_limit
        self._queries_per_run = max(1, queries_per_run)
        self._date_posted = date_posted
        self._tz = tz or ZoneInfo("Asia/Kolkata")
        self.max_age_hours = JSEARCH_DATE_WINDOWS.get(date_posted, 72)
        self._gap = WAKING_DAY / max(1, daily_limit)

    async def usage(self, now: datetime | None = None) -> tuple[int, int]:
        """(requests used this month, requests used today)."""
        local = (now or datetime.now(UTC)).astimezone(self._tz)
        return (
            await self._state.get_daily(MONTH_COUNTER, local.strftime("%Y-%m")),
            await self._state.get_daily(DAY_COUNTER, local.date().isoformat()),
        )

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]:
        if not self._api_key:
            raise SourceSkipped("add a free RAPIDAPI_KEY to .env to get LinkedIn, Naukri and Indeed jobs")
        if not roles:
            return []
        local = datetime.now(UTC).astimezone(self._tz)
        month, day = local.strftime("%Y-%m"), local.date().isoformat()
        used_month, used_day = await self.usage()
        if used_month >= self._monthly_limit:
            raise SourceSkipped(f"this month's free requests are used ({used_month}/{self._monthly_limit}); back on the 1st")
        if used_day >= self._daily_limit:
            raise SourceSkipped(f"today's share of the free plan is used ({used_day}/{self._daily_limit}); more tomorrow")
        last = await self._state.get(LAST_CALL_KEY)
        if isinstance(last, datetime):
            last = last if last.tzinfo else last.replace(tzinfo=UTC)
            if (wait_until := last + self._gap) > datetime.now(UTC):
                at = wait_until.astimezone(self._tz).strftime("%H:%M")
                raise SourceSkipped(f"next search at {at} (the free plan is spread over the day)")
        calls = min(self._queries_per_run, self._monthly_limit - used_month, self._daily_limit - used_day)
        await self._state.set(LAST_CALL_KEY, datetime.now(UTC))

        start = int(await self._state.get(ROTATION_KEY, 0) or 0)
        headers = {"X-RapidAPI-Key": self._api_key, "X-RapidAPI-Host": API_HOST}
        fetched_at = datetime.now(UTC)
        jobs: list[Job] = []
        asked: list[str] = []
        for offset in range(calls):
            role = roles[(start + offset) % len(roles)]
            # Count before calling: RapidAPI counts a request even when it fails.
            await self._state.increment_daily(MONTH_COUNTER, month)
            await self._state.increment_daily(DAY_COUNTER, day)
            params = {
                "query": f"{role} jobs in India",
                "page": 1,
                "num_pages": 1,
                "date_posted": self._date_posted,
                "country": "in",
            }
            try:
                data = await get_json(self._client, API_URL, params=params, headers=headers, attempts=1)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 429:
                    raise SourceSkipped("RapidAPI says the free plan's limit is reached; it resets monthly") from exc
                raise
            jobs.extend(job for item in data.get("data") or [] if (job := self._to_job(item, fetched_at)))
            asked.append(role)
        await self._state.set(ROTATION_KEY, (start + calls) % len(roles))
        logger.info("JSearch: %d jobs for %s (%d/%d requests this month)", len(jobs), ", ".join(asked),
                    used_month + calls, self._monthly_limit)
        return jobs

    def _to_job(self, item: dict[str, Any], fetched_at: datetime) -> Job | None:
        # date_posted already limits results to recent posts, so a post without a date counts as new.
        posted_at = (
            parse_datetime(item.get("job_posted_at_datetime_utc"))
            or parse_datetime(item.get("job_posted_at_timestamp"))
            or fetched_at
        )
        publisher = (item.get("job_publisher") or "").strip()
        links: list[ApplyLink] = []
        main = _http_url(item.get("job_apply_link"))
        if main:
            links.append(ApplyLink(publisher=publisher, url=main))
        for option in item.get("apply_options") or []:
            url = _http_url((option or {}).get("apply_link"))
            if url and all(link.url != url for link in links):
                links.append(ApplyLink(publisher=(option.get("publisher") or "").strip(), url=url))
        url = main or (links[0].url if links else None) or _http_url(item.get("job_google_link"))
        if not (item.get("job_id") and item.get("job_title") and url):
            return None
        location = ", ".join(p for p in (item.get("job_city"), item.get("job_state"), item.get("job_country")) if p)
        return Job(
            source=self.name,
            source_id=str(item["job_id"]),
            title=item["job_title"].strip(),
            company=item.get("employer_name") or "",
            location=location or item.get("job_location") or "",
            is_remote=bool(item.get("job_is_remote")),
            salary_min=to_float(item.get("job_min_salary")),
            salary_max=to_float(item.get("job_max_salary")),
            currency=item.get("job_salary_currency") or None,
            description=html_to_text(item.get("job_description")),
            url=url,
            publisher=publisher,
            apply_links=links[:MAX_APPLY_LINKS],
            posted_at=posted_at,
        )
