"""Remotive remote-jobs API (section 10.3).

Remotive's rules: at most 4 fetches a day, at most 2 requests a minute, link back to the
job's Remotive URL and name Remotive as the source. Its public feed is delayed by 24 hours,
so jobs up to 48 hours old are accepted.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.db.repositories import StateRepository
from app.models.job import Job
from app.sources.base import SourceSkipped, get_json, html_to_text, parse_datetime

logger = logging.getLogger(__name__)

API_URL = "https://remotive.com/api/remote-jobs"
MAX_FETCHES_PER_DAY = 4
MIN_INTERVAL = timedelta(hours=4)  # spreads the 4 daily fetches over the day, whatever the search interval
LAST_FETCH_KEY = "remotive:last_fetch_at"
DAILY_COUNTER = "remotive_fetches"


class RemotiveSource:
    name = "remotive"
    label = "Remotive"
    max_age_hours = 48

    def __init__(self, client: httpx.AsyncClient, state: StateRepository) -> None:
        self._client = client
        self._state = state

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]:
        now = datetime.now(UTC)
        last = await self._state.get(LAST_FETCH_KEY)
        if isinstance(last, datetime):
            last = last if last.tzinfo else last.replace(tzinfo=UTC)
            if now - last < MIN_INTERVAL:
                minutes = int((now - last).total_seconds() // 60)
                raise SourceSkipped(f"checked {minutes} min ago (Remotive allows 4 checks a day)")
        day = now.date().isoformat()
        if await self._state.get_daily(DAILY_COUNTER, day) >= MAX_FETCHES_PER_DAY:
            raise SourceSkipped("already checked 4 times today (Remotive's limit)")

        await self._state.increment_daily(DAILY_COUNTER, day)
        await self._state.set(LAST_FETCH_KEY, now)
        data = await get_json(self._client, API_URL, params={"category": "software-dev"}, attempts=1)
        jobs = [job for item in data.get("jobs", []) if (job := self._to_job(item))]
        logger.info("Remotive: %d jobs in feed", len(jobs))
        return jobs

    def _to_job(self, item: dict[str, Any]) -> Job | None:
        posted_at = parse_datetime(item.get("publication_date"))
        if not (item.get("id") and item.get("title") and item.get("url") and posted_at):
            return None
        tags = item.get("tags") or []
        return Job(
            source=self.name,
            source_id=str(item["id"]),
            title=html_to_text(item["title"]),
            company=item.get("company_name") or "",
            location=item.get("candidate_required_location") or "",
            is_remote=True,
            salary_text=(item.get("salary") or "").strip() or None,
            description=html_to_text(item.get("description")),
            tags=[str(t) for t in tags] if isinstance(tags, list) else [],
            url=item["url"],
            posted_at=posted_at,
        )
