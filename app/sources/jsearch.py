"""Optional JSearch source (LinkedIn, Indeed, Glassdoor via Google for Jobs) behind JSEARCH_ENABLED.

RapidAPI's free plan is small, so at most 2 calls are made per run.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.models.job import Job
from app.sources.base import SourceSkipped, get_json, html_to_text, parse_datetime, split_locations, to_float

logger = logging.getLogger(__name__)

API_URL = "https://jsearch.p.rapidapi.com/search"
API_HOST = "jsearch.p.rapidapi.com"
MAX_CALLS_PER_RUN = 2


class JSearchSource:
    name = "jsearch"
    label = "JSearch"
    max_age_hours = 24

    def __init__(self, client: httpx.AsyncClient, api_key: str) -> None:
        self._client = client
        self._api_key = api_key.strip()

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]:
        if not self._api_key:
            raise SourceSkipped("add RAPIDAPI_KEY to .env")
        cities = split_locations(locations)
        place = cities[0] if cities else "India"
        headers = {"X-RapidAPI-Key": self._api_key, "X-RapidAPI-Host": API_HOST}
        jobs: list[Job] = []
        for role in roles[:MAX_CALLS_PER_RUN]:
            params = {"query": f"{role} in {place}", "page": 1, "num_pages": 1, "date_posted": "today", "country": "in"}
            data = await get_json(self._client, API_URL, params=params, headers=headers, attempts=2)
            jobs.extend(job for item in data.get("data", []) if (job := self._to_job(item)))
        logger.info("JSearch: %d jobs", len(jobs))
        return jobs

    def _to_job(self, item: dict[str, Any]) -> Job | None:
        posted_at = parse_datetime(item.get("job_posted_at_datetime_utc")) or parse_datetime(
            item.get("job_posted_at_timestamp")
        )
        url = item.get("job_apply_link") or item.get("job_google_link")
        if not (item.get("job_id") and item.get("job_title") and url and posted_at):
            return None
        location = ", ".join(p for p in (item.get("job_city"), item.get("job_state"), item.get("job_country")) if p)
        return Job(
            source=self.name,
            source_id=str(item["job_id"]),
            title=item["job_title"],
            company=item.get("employer_name") or "",
            location=location,
            is_remote=bool(item.get("job_is_remote")),
            salary_min=to_float(item.get("job_min_salary")),
            salary_max=to_float(item.get("job_max_salary")),
            currency=item.get("job_salary_currency") or None,
            description=html_to_text(item.get("job_description")),
            url=url,
            posted_at=posted_at,
        )
