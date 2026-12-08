"""Adzuna job search API: the main source for Indian jobs (section 10.3)."""

from __future__ import annotations

import asyncio
import logging
from itertools import product
from typing import Any

import httpx

from app.models.job import Job
from app.sources.base import SourceSkipped, get_json, html_to_text, parse_datetime, split_locations, to_float

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"
MAX_CALLS_PER_RUN = 6  # one call per role x city, capped
RESULTS_PER_PAGE = 50
_CURRENCY = {"in": "INR", "gb": "GBP", "us": "USD", "ca": "CAD", "au": "AUD", "sg": "SGD"}


class AdzunaSource:
    name = "adzuna"
    label = "Adzuna"
    max_age_hours = 24

    def __init__(self, client: httpx.AsyncClient, app_id: str, app_key: str, country: str = "in") -> None:
        self._client = client
        self._app_id = app_id.strip()
        self._app_key = app_key.strip()
        self._country = country.strip().lower() or "in"
        self._limit = asyncio.Semaphore(3)

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]:
        if not (self._app_id and self._app_key):
            raise SourceSkipped("add ADZUNA_APP_ID and ADZUNA_APP_KEY to .env (Adzuna API access is a paid plan)")
        cities: list[str | None] = list(split_locations(locations)) or [None]
        queries = list(product(roles, cities))[:MAX_CALLS_PER_RUN]
        results = await asyncio.gather(*(self._query(role, city) for role, city in queries), return_exceptions=True)

        jobs: list[Job] = []
        errors: list[BaseException] = []
        for result in results:
            if isinstance(result, BaseException):
                errors.append(result)
            else:
                jobs.extend(result)
        if errors and not jobs:
            raise errors[0]
        if errors:
            logger.warning("Adzuna: %d of %d queries failed", len(errors), len(queries))
        return jobs

    async def _query(self, role: str, city: str | None) -> list[Job]:
        params: dict[str, Any] = {
            "app_id": self._app_id,
            "app_key": self._app_key,
            "what": role,
            "max_days_old": 1,
            "results_per_page": RESULTS_PER_PAGE,
            "sort_by": "date",
            "content-type": "application/json",
        }
        if city:
            params["where"] = city
        async with self._limit:
            data = await get_json(self._client, SEARCH_URL.format(country=self._country), params=params)
        jobs = [job for item in data.get("results", []) if (job := self._to_job(item))]
        logger.info("Adzuna %r in %s: %d jobs", role, city or "all locations", len(jobs))
        return jobs

    def _to_job(self, item: dict[str, Any]) -> Job | None:
        posted_at = parse_datetime(item.get("created"))
        url = item.get("redirect_url")
        if not (item.get("id") and item.get("title") and url and posted_at):
            return None
        return Job(
            source=self.name,
            source_id=str(item["id"]),
            title=html_to_text(item["title"]),
            company=(item.get("company") or {}).get("display_name", "") or "",
            location=(item.get("location") or {}).get("display_name", "") or "",
            is_remote=False,
            salary_min=to_float(item.get("salary_min")),
            salary_max=to_float(item.get("salary_max")),
            salary_predicted=str(item.get("salary_is_predicted")) == "1",
            currency=_CURRENCY.get(self._country),
            description=html_to_text(item.get("description")),
            url=url,
            posted_at=posted_at,
        )
