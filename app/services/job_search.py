"""The job flow (section 4): query sources in parallel, keep fresh jobs, de-duplicate, score, store, pick the best new ones."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.db.repositories import JobRepository, StateRepository
from app.models.job import Job, JobStatus
from app.models.profile import Profile
from app.services.matcher import score_job
from app.sources.base import JobSource, SourceSkipped, describe_error, is_tech_title, remote_region_ok

logger = logging.getLogger(__name__)

MAX_JOBS_PER_RUN = 10
DEFAULT_MAX_AGE_HOURS = 24
LAST_RUN_KEY = "last_job_run"
LIST_DAYS = 7  # the job list shows matches posted in the last week
LIST_LIMIT = 30
NEWEST_DAYS = 3  # "newest jobs": every tech job in India from the last 3 days
NEWEST_LIMIT = 100
LISTABLE = [JobStatus.NEW, JobStatus.SENT, JobStatus.SAVED]  # not applied, not dismissed


@dataclass
class SourceReport:
    label: str
    count: int = 0  # fresh jobs this source returned
    skipped: str | None = None
    error: str | None = None


@dataclass
class SearchOutcome:
    reports: list[SourceReport]
    stored_new: int
    jobs: list[Job]  # best new matches to send now, highest score first
    more_available: int = 0
    hidden_low_score: int = 0
    region_filtered: int = 0
    sources_failed: list[str] = field(default_factory=list)


def unique_jobs(jobs: list[Job]) -> list[Job]:
    """Drop repeats inside one batch: same id, or the same job seen on two sources."""
    seen: set[str] = set()
    result: list[Job] = []
    for job in jobs:
        if job.job_id in seen or job.fingerprint in seen:
            continue
        seen.update((job.job_id, job.fingerprint))
        result.append(job)
    return result


def apply_score(job: Job, profile: Profile) -> Job:
    match = score_job(job, profile)
    job.score = match.score
    job.matched_skills = match.matched_skills
    return job


class JobSearchService:
    def __init__(
        self,
        sources: list[JobSource],
        jobs: JobRepository,
        state: StateRepository,
        min_score: int,
    ) -> None:
        self._sources = sources
        self._jobs = jobs
        self._state = state
        self._min_score = min_score
        self._max_age = {s.name: s.max_age_hours for s in sources}
        self._lock = asyncio.Lock()  # a manual /jobs and a scheduled run must not overlap

    @property
    def min_score(self) -> int:
        return self._min_score

    def _is_fresh(self, job: Job, now: datetime) -> bool:
        hours = self._max_age.get(job.source, DEFAULT_MAX_AGE_HOURS)
        return job.posted_at >= now - timedelta(hours=hours)

    async def find_new_jobs(self, profile: Profile, limit: int = MAX_JOBS_PER_RUN) -> SearchOutcome:
        async with self._lock:
            now = datetime.now(UTC)
            fetched, reports = await self._fetch_all(profile)

            fresh = [j for j in fetched if self._is_fresh(j, now)]
            relevant = [j for j in fresh if not j.is_remote or remote_region_ok(j.location)]
            region_filtered = len(fresh) - len(relevant)
            per_source = Counter(j.source for j in relevant)
            for source, report in zip(self._sources, reports, strict=True):
                if report.skipped is None and report.error is None:
                    report.count = per_source.get(source.name, 0)

            batch = [apply_score(j, profile) for j in unique_jobs(relevant)]
            stored = await self._jobs.insert_new(batch, now)

            # Re-score everything still unsent, so profile edits take effect immediately.
            oldest = now - timedelta(hours=max(self._max_age.values(), default=DEFAULT_MAX_AGE_HOURS))
            unsent = [apply_score(j, profile) for j in await self._jobs.find_unsent_since(oldest)]
            unsent = [j for j in unsent if self._is_fresh(j, now)]
            matching = [j for j in unsent if j.score >= self._min_score]
            matching.sort(key=lambda j: (j.score, j.posted_at), reverse=True)

            await self._state.set(LAST_RUN_KEY, now)
            logger.info(
                "Job search: %d fetched, %d fresh, %d stored new, %d matching unsent",
                len(fetched),
                len(relevant),
                stored,
                len(matching),
            )
            return SearchOutcome(
                reports=reports,
                stored_new=stored,
                jobs=matching[:limit],
                more_available=max(0, len(matching) - limit),
                hidden_low_score=len(unsent) - len(matching),
                region_filtered=region_filtered,
                sources_failed=[r.label for r in reports if r.error],
            )

    async def mark_sent(self, job: Job) -> None:
        await self._jobs.mark_sent(job)

    async def recent_matches(self, profile: Profile, days: int = LIST_DAYS, limit: int = LIST_LIMIT) -> list[Job]:
        """Your best matches from the last `days` days, shown before or not, that you haven't
        applied to or dismissed. This is the job list: it is never empty while matches exist."""
        since = datetime.now(UTC) - timedelta(days=days)
        jobs = [apply_score(j, profile) for j in await self._jobs.find_recent(since, LISTABLE)]
        matching = [j for j in jobs if j.score >= self._min_score]
        matching.sort(key=lambda j: (j.score, j.posted_at), reverse=True)
        return matching[:limit]

    async def newest(self, profile: Profile, days: int = NEWEST_DAYS, limit: int = NEWEST_LIMIT) -> list[Job]:
        """Every tech job in India from the last `days` days, newest first, whatever its score."""
        since = datetime.now(UTC) - timedelta(days=days)
        jobs = await self._jobs.find_recent(since, LISTABLE)
        tech = [apply_score(j, profile) for j in jobs if is_tech_title(j.title)]
        tech.sort(key=lambda j: j.posted_at, reverse=True)
        return tech[:limit]

    async def get_job(self, fingerprint: str, profile: Profile | None = None) -> Job | None:
        job = await self._jobs.get_by_fingerprint(fingerprint)
        return apply_score(job, profile) if job and profile else job

    async def _fetch_all(self, profile: Profile) -> tuple[list[Job], list[SourceReport]]:
        results = await asyncio.gather(
            *(s.search(profile.primary_roles, profile.preferred_locations) for s in self._sources),
            return_exceptions=True,
        )
        jobs: list[Job] = []
        reports: list[SourceReport] = []
        for source, result in zip(self._sources, results, strict=True):
            report = SourceReport(label=source.label)
            if isinstance(result, SourceSkipped):
                report.skipped = str(result)
            elif isinstance(result, BaseException):
                report.error = describe_error(result)
                logger.warning("Source %s failed: %s", source.name, report.error)
            else:
                jobs.extend(result)
            reports.append(report)
        return jobs, reports
