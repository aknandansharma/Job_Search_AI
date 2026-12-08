"""Company career boards: public Greenhouse, Lever and Ashby job feeds (guide section 16, version 1.3).

Free, no key, posted straight by the company, with exact posting dates. Only jobs in India
(or remote and open to India) are kept. Boards are listed in COMPANY_BOARDS in .env.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.models.job import Job
from app.sources.base import get_json, html_to_text, in_or_open_to_india, parse_datetime

logger = logging.getLogger(__name__)

ATS_URLS = {
    "lever": "https://api.lever.co/v0/postings/{token}?mode=json",
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{token}",
}
GREENHOUSE_JOB_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job_id}"
MAX_GREENHOUSE_DETAILS = 25  # per board per run; Greenhouse lists have no description, so we fetch it per job
_TOKEN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@dataclass(frozen=True)
class Board:
    ats: str  # lever | greenhouse | ashby
    token: str  # the company's board name, e.g. "paytm"
    name: str  # shown to you, e.g. "Paytm"

    @property
    def key(self) -> str:
        return f"{self.ats}:{self.token}"


def parse_boards(spec: str) -> list[Board]:
    """'lever:paytm, greenhouse:groww, lever:cred=CRED' -> boards. An optional '=Name' sets the display name."""
    boards: list[Board] = []
    for raw in spec.split(","):
        entry = raw.strip()
        if not entry:
            continue
        board_part, _, name = entry.partition("=")
        ats, _, token = board_part.strip().lower().partition(":")
        if ats not in ATS_URLS or not _TOKEN.match(token):
            raise ValueError(f"bad COMPANY_BOARDS entry {entry!r}; use ats:board, e.g. lever:paytm")
        display = name.strip() or token.replace("-", " ").replace("_", " ").title()
        if all(b.key != f"{ats}:{token}" for b in boards):
            boards.append(Board(ats, token, display))
    return boards


class CompanyBoardsSource:
    name = "company"
    label = "Company careers"

    def __init__(self, client: httpx.AsyncClient, boards: list[Board], max_age_days: int = 7) -> None:
        self._client = client
        self._boards = boards
        self.max_age_hours = max_age_days * 24
        self._limit = asyncio.Semaphore(5)
        self._greenhouse_text: dict[str, str] = {}  # job id -> description, kept for the process lifetime

    async def search(self, roles: list[str], locations: list[str]) -> list[Job]:
        cutoff = datetime.now(UTC) - timedelta(hours=self.max_age_hours)
        results = await asyncio.gather(*(self._board_jobs(b, cutoff) for b in self._boards), return_exceptions=True)
        jobs: list[Job] = []
        failed: list[str] = []
        for board, result in zip(self._boards, results, strict=True):
            if isinstance(result, BaseException):
                failed.append(board.key)
                logger.warning("Company board %s failed: %s", board.key, type(result).__name__)
            else:
                jobs.extend(result)
        if failed and len(failed) == len(self._boards):
            raise next(r for r in results if isinstance(r, BaseException))
        logger.info("Company boards: %d India jobs from %d boards (%d failed)", len(jobs), len(self._boards), len(failed))
        return jobs

    async def _board_jobs(self, board: Board, cutoff: datetime) -> list[Job]:
        async with self._limit:
            data = await get_json(self._client, ATS_URLS[board.ats].format(token=board.token), attempts=2)
        if board.ats == "lever":
            jobs = [self._lever_job(board, item) for item in data if isinstance(item, dict)]
        elif board.ats == "ashby":
            jobs = [self._ashby_job(board, item) for item in data.get("jobs", []) if item.get("isListed", True)]
        else:
            jobs = await self._greenhouse_jobs(board, data.get("jobs", []), cutoff)
        return [j for j in jobs if j and j.posted_at >= cutoff and in_or_open_to_india(j.location, j.is_remote)]

    # ------------------------------------------------------------------ Lever

    def _lever_job(self, board: Board, item: dict[str, Any]) -> Job | None:
        categories = item.get("categories") or {}
        locations = [categories.get("location") or "", *(categories.get("allLocations") or [])]
        location = ", ".join(dict.fromkeys(loc for loc in locations if loc))
        if item.get("country") == "IN" and not location:
            location = "India"
        posted_at = parse_datetime(int(item["createdAt"]) // 1000) if item.get("createdAt") else None
        if not (item.get("id") and item.get("text") and item.get("hostedUrl") and posted_at):
            return None
        # Requirements lists first: they name the skills, and the stored description is capped.
        lists = " ".join(f"{part.get('text', '')}: {html_to_text(part.get('content'))}" for part in item.get("lists") or [])
        description = " ".join(p for p in (lists, item.get("descriptionPlain") or "", item.get("additionalPlain") or "") if p)
        return Job(
            source=self.name,
            source_id=f"lever-{board.token}-{item['id']}",
            title=item["text"].strip(),
            company=board.name,
            location=location,
            is_remote=(item.get("workplaceType") or "").lower() == "remote",
            description=" ".join(description.split()),
            url=item["hostedUrl"],
            posted_at=posted_at,
        )

    # ------------------------------------------------------------------ Ashby

    def _ashby_job(self, board: Board, item: dict[str, Any]) -> Job | None:
        posted_at = parse_datetime(item.get("publishedAt"))
        if not (item.get("id") and item.get("title") and item.get("jobUrl") and posted_at):
            return None
        locations = [item.get("location") or "", *((s or {}).get("location", "") for s in item.get("secondaryLocations") or [])]
        return Job(
            source=self.name,
            source_id=f"ashby-{board.token}-{item['id']}",
            title=item["title"].strip(),
            company=board.name,
            location=", ".join(dict.fromkeys(loc for loc in locations if loc)),
            is_remote=bool(item.get("isRemote")) or (item.get("workplaceType") or "").lower() == "remote",
            description=" ".join((item.get("descriptionPlain") or html_to_text(item.get("descriptionHtml"))).split()),
            url=item["jobUrl"],
            posted_at=posted_at,
        )

    # ------------------------------------------------------------------ Greenhouse

    async def _greenhouse_jobs(self, board: Board, items: list[dict[str, Any]], cutoff: datetime) -> list[Job | None]:
        wanted = []
        for item in items:
            posted_at = parse_datetime(item.get("first_published") or item.get("updated_at"))
            location = (item.get("location") or {}).get("name", "") or ""
            is_remote = "remote" in location.lower()
            if posted_at and posted_at >= cutoff and in_or_open_to_india(location, is_remote):
                wanted.append((item, posted_at, location, is_remote))
        wanted = wanted[:MAX_GREENHOUSE_DETAILS]
        texts = await asyncio.gather(*(self._greenhouse_text_for(board, item) for item, *_ in wanted), return_exceptions=True)

        jobs: list[Job | None] = []
        for (item, posted_at, location, is_remote), text in zip(wanted, texts, strict=True):
            if not (item.get("id") and item.get("title") and item.get("absolute_url")):
                continue
            jobs.append(
                Job(
                    source=self.name,
                    source_id=f"greenhouse-{board.token}-{item['id']}",
                    title=item["title"].strip(),
                    company=board.name,
                    location=location,
                    is_remote=is_remote,
                    description="" if isinstance(text, BaseException) else text,
                    url=item["absolute_url"],
                    posted_at=posted_at,
                )
            )
        return jobs

    async def _greenhouse_text_for(self, board: Board, item: dict[str, Any]) -> str:
        job_id = str(item.get("id"))
        if job_id not in self._greenhouse_text:
            async with self._limit:
                detail = await get_json(
                    self._client, GREENHOUSE_JOB_URL.format(token=board.token, job_id=job_id), attempts=2
                )
            # Greenhouse returns the description as HTML-escaped HTML.
            self._greenhouse_text[job_id] = html_to_text(html.unescape(detail.get("content") or ""))
        return self._greenhouse_text[job_id]
