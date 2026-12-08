"""RemoteOK remote-jobs API (section 10.3).

RemoteOK's rules: link back to the job's URL on Remote OK and name Remote OK as the source.
Results are cached for an hour. Its feed lags by about a day, so jobs up to 48 hours old are accepted.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.db.repositories import StateRepository
from app.models.job import Job
from app.sources.base import get_json, html_to_text, parse_datetime, to_float

logger = logging.getLogger(__name__)

API_URL = "https://remoteok.com/api"
CACHE_TTL = timedelta(hours=1)
LAST_FETCH_KEY = "remoteok:last_fetch_at"


class RemoteOKSource:
    name = "remoteok"
    label = "Remote OK"
    max_age_hours = 48

    def __init__(self, client: httpx.AsyncClient, state: StateRepository) -> None:
        self._client = client
        self._state = state
        self._cache: tuple[datetime, list[dict[str, Any]]] | None = None

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]:
        now = datetime.now(UTC)
        if self._cache and now - self._cache[0] < CACHE_TTL:
            items = self._cache[1]
        else:
            data = await get_json(self._client, API_URL, attempts=2)
            # The first element is RemoteOK's legal notice, not a job.
            items = [i for i in data if isinstance(i, dict) and i.get("id") and i.get("position")]
            self._cache = (now, items)
            await self._state.set(LAST_FETCH_KEY, now)
        jobs = [job for item in items if (job := self._to_job(item))]
        logger.info("Remote OK: %d jobs in feed", len(jobs))
        return jobs

    def _to_job(self, item: dict[str, Any]) -> Job | None:
        posted_at = parse_datetime(item.get("epoch")) or parse_datetime(item.get("date"))
        url = item.get("url")  # must be the remoteok.com page (their attribution rule)
        if not (url and posted_at):
            return None
        salary_min, salary_max = to_float(item.get("salary_min")), to_float(item.get("salary_max"))
        tags = item.get("tags") or []
        return Job(
            source=self.name,
            source_id=str(item["id"]),
            title=html_to_text(item["position"]),
            company=item.get("company") or "",
            location=item.get("location") or "",
            is_remote=True,
            salary_min=salary_min,
            salary_max=salary_max,
            currency="USD" if (salary_min or salary_max) else None,
            description=html_to_text(item.get("description")),
            tags=[str(t) for t in tags] if isinstance(tags, list) else [],
            url=url,
            posted_at=posted_at,
        )
