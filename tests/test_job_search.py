"""The search pipeline: freshness, region filter, de-duplication, scoring, top 10, no repeats."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx

from app.db.repositories import JobRepository
from app.models.job import JobStatus
from app.services.job_search import unique_jobs
from app.sources.base import SourceSkipped
from tests.fakes import FakeDB, FakeSource, make_job, make_profile, make_services

NOW = datetime.now(UTC)


async def run_and_send(services, profile=None):
    """What /jobs does: search, then mark everything shown as sent."""
    outcome = await services.job_search.find_new_jobs(profile or make_profile())
    for job in outcome.jobs:
        await services.job_search.mark_sent(job)
    return outcome


async def test_one_failing_source_does_not_stop_the_others():
    services = make_services(
        sources=[
            FakeSource("adzuna", error=httpx.ConnectError("boom")),
            FakeSource("remoteok", jobs=[make_job(source="remoteok", is_remote=True, location="Worldwide")],
                       max_age_hours=48, label="Remote OK"),
        ]
    )
    outcome = await services.job_search.find_new_jobs(make_profile())
    assert [j.source for j in outcome.jobs] == ["remoteok"]
    assert outcome.reports[0].error == "network error"
    assert outcome.sources_failed == ["Adzuna"]
    assert outcome.reports[1].count == 1


async def test_skipped_source_is_reported_separately():
    services = make_services(sources=[FakeSource("adzuna", error=SourceSkipped("add keys"))])
    outcome = await services.job_search.find_new_jobs(make_profile())
    assert outcome.reports[0].skipped == "add keys"
    assert outcome.reports[0].error is None
    assert outcome.jobs == []


async def test_running_twice_does_not_repeat_jobs():
    source = FakeSource("adzuna", jobs=[make_job(source_id=str(i), company=f"Co {i}") for i in range(3)])
    services = make_services(sources=[source])
    first = await run_and_send(services)
    second = await run_and_send(services)
    assert len(first.jobs) == 3
    assert second.jobs == []
    assert second.stored_new == 0


async def test_shows_at_most_ten_best_first_and_keeps_the_rest_for_next_time():
    jobs = [make_job(source_id=str(i), company=f"Co {i}") for i in range(13)]
    jobs[5].title = "Node.js Developer (Full Stack)"  # same score; ordering is by score then recency
    jobs.append(make_job(source_id="weak", company="Weak", title="Full Stack Engineer", description="React only"))
    services = make_services(sources=[FakeSource("adzuna", jobs=jobs)])

    first = await run_and_send(services)
    assert len(first.jobs) == 10
    assert first.more_available == 4
    assert [j.score for j in first.jobs] == sorted((j.score for j in first.jobs), reverse=True)
    assert "weak" not in {j.source_id for j in first.jobs}  # the weakest match waits

    second = await run_and_send(services)
    assert len(second.jobs) == 4
    assert second.jobs[-1].source_id == "weak"


async def test_low_scores_are_hidden():
    weak = make_job(source_id="w", title="Accountant", description="Tally and GST. 8+ years.")
    services = make_services(sources=[FakeSource("adzuna", jobs=[weak, make_job()])])
    outcome = await services.job_search.find_new_jobs(make_profile())
    assert [j.source_id for j in outcome.jobs] == ["1"]
    assert outcome.hidden_low_score == 1


async def test_old_jobs_are_dropped_per_source_window():
    old_adzuna = make_job(source_id="old", posted_at=NOW - timedelta(hours=30))
    remote_30h = make_job(source="remoteok", source_id="r", is_remote=True, location="Worldwide",
                          posted_at=NOW - timedelta(hours=30))
    services = make_services(
        sources=[FakeSource("adzuna", jobs=[old_adzuna]), FakeSource("remoteok", jobs=[remote_30h], max_age_hours=48)]
    )
    outcome = await services.job_search.find_new_jobs(make_profile())
    assert [j.job_id for j in outcome.jobs] == ["remoteok:r"]  # Adzuna allows 24 h, Remote OK 48 h


async def test_remote_jobs_limited_to_other_regions_are_filtered():
    us_only = make_job(source="remoteok", source_id="us", is_remote=True, location="US Only", company="A")
    asia = make_job(source="remoteok", source_id="asia", is_remote=True, location="Asia", company="B")
    services = make_services(sources=[FakeSource("remoteok", jobs=[us_only, asia], max_age_hours=48)])
    outcome = await services.job_search.find_new_jobs(make_profile())
    assert [j.source_id for j in outcome.jobs] == ["asia"]
    assert outcome.region_filtered == 1


async def test_same_job_on_two_sources_is_shown_once():
    on_remotive = make_job(source="remotive", source_id="10", is_remote=True, location="Worldwide")
    on_remoteok = make_job(source="remoteok", source_id="99", is_remote=True, location="")
    services = make_services(
        sources=[FakeSource("remotive", jobs=[on_remotive], max_age_hours=48),
                 FakeSource("remoteok", jobs=[on_remoteok], max_age_hours=48)]
    )
    outcome = await services.job_search.find_new_jobs(make_profile())
    assert len(outcome.jobs) == 1
    assert outcome.stored_new == 1


async def test_same_job_seen_again_later_from_another_source_is_not_repeated():
    services = make_services(sources=[FakeSource("remotive", max_age_hours=48), FakeSource("remoteok", max_age_hours=48)])
    services.job_search._sources[0].jobs = [make_job(source="remotive", source_id="10", is_remote=True)]
    await run_and_send(services)
    services.job_search._sources[0].jobs = []
    services.job_search._sources[1].jobs = [make_job(source="remoteok", source_id="99", is_remote=True)]
    assert (await run_and_send(services)).jobs == []


async def test_profile_edits_rescore_jobs_already_stored():
    designer_job = make_job(title="UI Designer", description="Figma and Sketch")
    services = make_services(sources=[FakeSource("adzuna", jobs=[designer_job])])
    assert (await services.job_search.find_new_jobs(make_profile())).jobs == []
    designer = make_profile(primary_roles=["UI Designer"], skills=["Figma", "Sketch"])
    outcome = await services.job_search.find_new_jobs(designer)
    assert [j.title for j in outcome.jobs] == ["UI Designer"]


def test_unique_jobs_keeps_first_of_each_duplicate():
    a = make_job(source_id="1")
    a_again = make_job(source_id="1", title="Different title")
    same_elsewhere = make_job(source="jsearch", source_id="x")
    other = make_job(source_id="2", company="Other Co")
    assert unique_jobs([a, a_again, same_elsewhere, other]) == [a, other]


async def test_repository_status_changes_and_counts():
    db = FakeDB()
    repo = JobRepository(db)
    job = make_job()
    assert await repo.insert_new([job]) == 1
    assert await repo.insert_new([job]) == 0
    saved = await repo.set_status(job.fingerprint, JobStatus.SAVED)
    assert saved.status == "saved"
    assert [j.job_id for j in await repo.list_by_status(JobStatus.SAVED)] == [job.job_id]
    assert await repo.set_status("0" * 40, JobStatus.SAVED) is None
    counts = await repo.count_by_status()
    assert counts["saved"] == 1 and counts["new"] == 0
