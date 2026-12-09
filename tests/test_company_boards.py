"""Company career boards (Lever, Greenhouse, Ashby) against simulated responses."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from tenacity import wait_none

from app.bot.formatters import format_job
from app.sources import base
from app.sources.base import in_or_open_to_india
from app.sources.company_boards import Board, CompanyBoardsSource, parse_boards
from tests.fakes import make_job

NOW = datetime.now(UTC)
RECENT_MS = int((NOW - timedelta(days=2)).timestamp() * 1000)
OLD_MS = int((NOW - timedelta(days=30)).timestamp() * 1000)


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(base, "wait_exponential", lambda **_: wait_none())


def test_parse_boards():
    boards = parse_boards(" lever:paytm, greenhouse:groww ,lever:cred=CRED, lever:paytm, ashby:big-co")
    assert [(b.ats, b.token, b.name) for b in boards] == [
        ("lever", "paytm", "Paytm"), ("greenhouse", "groww", "Groww"), ("lever", "cred", "CRED"), ("ashby", "big-co", "Big Co")
    ]
    assert parse_boards("") == []


@pytest.mark.parametrize("bad", ["workday:acme", "lever", "lever:Bad Token", "paytm"])
def test_parse_boards_rejects_bad_entries(bad):
    with pytest.raises(ValueError, match="COMPANY_BOARDS"):
        parse_boards(bad)


@pytest.mark.parametrize(
    ("location", "remote", "ok"),
    [("Bangalore, Karnataka", False, True), ("Gurugram", False, True), ("Remote - India", True, True),
     ("Remote - APAC", True, True), ("Remote", True, False), ("San Francisco, CA", False, False),
     ("Dublin, Ireland", False, False)],
)
def test_in_or_open_to_india(location, remote, ok):
    assert in_or_open_to_india(location, remote) is ok


LEVER = [
    {"id": "a1", "text": "Full Stack Developer", "createdAt": RECENT_MS, "hostedUrl": "https://jobs.lever.co/paytm/a1",
     "categories": {"location": "Bangalore, Karnataka", "allLocations": ["Bangalore, Karnataka", "Noida"]},
     "workplaceType": "onsite", "descriptionPlain": "About us.",
     "lists": [{"text": "Requirements", "content": "<li>Node.js</li><li>React</li>"}], "additionalPlain": "Perks."},
    {"id": "a2", "text": "Engineer", "createdAt": RECENT_MS, "hostedUrl": "https://jobs.lever.co/paytm/a2",
     "categories": {"location": "Toronto"}, "workplaceType": "onsite"},
    {"id": "a3", "text": "Old role", "createdAt": OLD_MS, "hostedUrl": "https://jobs.lever.co/paytm/a3",
     "categories": {"location": "Pune"}},
]
GREENHOUSE_LIST = {"jobs": [
    {"id": 11, "title": "Backend Engineer", "first_published": (NOW - timedelta(days=1)).isoformat(),
     "location": {"name": "Bengaluru, India"}, "absolute_url": "https://job-boards.greenhouse.io/groww/jobs/11",
     "company_name": "Groww"},
    {"id": 12, "title": "Engineer", "first_published": (NOW - timedelta(days=1)).isoformat(),
     "location": {"name": "New York"}, "absolute_url": "https://x/12"},
]}
GREENHOUSE_DETAIL = {"id": 11, "content": "&lt;p&gt;We use &lt;b&gt;Node.js&lt;/b&gt; &amp;amp; Kafka&lt;/p&gt;"}
ASHBY = {"jobs": [
    {"id": "z1", "title": "React Developer", "location": "India", "isRemote": True, "workplaceType": "Remote",
     "publishedAt": (NOW - timedelta(hours=5)).isoformat(), "jobUrl": "https://jobs.ashbyhq.com/atlan/z1",
     "descriptionPlain": "React and TypeScript", "isListed": True, "secondaryLocations": []},
    {"id": "z2", "title": "Hidden", "location": "India", "publishedAt": NOW.isoformat(),
     "jobUrl": "https://jobs.ashbyhq.com/atlan/z2", "isListed": False},
]}


def handler_for(requests: list[str], failing: set[str] = frozenset()):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if any(name in url for name in failing):
            return httpx.Response(404)
        if "api.lever.co" in url:
            return httpx.Response(200, json=LEVER)
        if url.endswith("/jobs/11"):
            return httpx.Response(200, json=GREENHOUSE_DETAIL)
        if "greenhouse.io" in url:
            return httpx.Response(200, json=GREENHOUSE_LIST)
        return httpx.Response(200, json=ASHBY)
    return handler


BOARDS = [Board("lever", "paytm", "Paytm"), Board("greenhouse", "groww", "Groww"), Board("ashby", "atlan", "Atlan")]


async def test_keeps_recent_india_jobs_from_all_three_ats():
    requests: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_for(requests))) as client:
        jobs = await CompanyBoardsSource(client, BOARDS, max_age_days=7).search(["Dev"], [])

    by_title = {j.title: j for j in jobs}
    assert set(by_title) == {"Full Stack Developer", "Backend Engineer", "React Developer"}
    lever = by_title["Full Stack Developer"]
    assert lever.job_id == "company:lever-paytm-a1"
    assert lever.company == "Paytm" and lever.location == "Bangalore, Karnataka, Noida"
    assert lever.description.startswith("Requirements: Node.js React")  # requirements first
    gh = by_title["Backend Engineer"]
    assert gh.description == "We use Node.js & Kafka"  # HTML-escaped HTML decoded
    assert by_title["React Developer"].is_remote
    assert not any(u.endswith("/jobs/12") for u in requests)  # no detail fetch for non-India jobs


async def test_one_board_failing_does_not_stop_the_others():
    requests: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_for(requests, {"api.lever.co"}))) as client:
        jobs = await CompanyBoardsSource(client, BOARDS).search(["Dev"], [])
    assert {j.title for j in jobs} == {"Backend Engineer", "React Developer"}


async def test_all_boards_failing_raises():
    requests: list[str] = []
    transport = httpx.MockTransport(handler_for(requests, {"lever", "greenhouse", "ashby"}))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await CompanyBoardsSource(client, BOARDS).search(["Dev"], [])


async def test_greenhouse_descriptions_are_cached_between_runs():
    requests: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_for(requests))) as client:
        source = CompanyBoardsSource(client, [Board("greenhouse", "groww", "Groww")])
        await source.search(["Dev"], [])
        await source.search(["Dev"], [])
    assert sum(u.endswith("/jobs/11") for u in requests) == 1


SMARTRECRUITERS_LIST = {"content": [
    {"id": "744", "name": "Full Stack Developer", "releasedDate": (NOW - timedelta(days=1)).isoformat(),
     "company": {"identifier": "Freshworks", "name": "Freshworks"},
     "location": {"city": "Bengaluru", "region": "", "country": "in", "remote": False}},
    {"id": "745", "name": "Advisory Account Manager", "releasedDate": NOW.isoformat(),
     "company": {"identifier": "Freshworks"}, "location": {"city": "Chennai", "country": "in"}},
    {"id": "746", "name": "Backend Engineer", "releasedDate": (NOW - timedelta(days=30)).isoformat(),
     "company": {"identifier": "Freshworks"}, "location": {"city": "Chennai", "country": "in"}},
]}
SMARTRECRUITERS_DETAIL = {"jobAd": {"sections": {
    "companyDescription": {"text": "<p>About Freshworks</p>"},
    "jobDescription": {"text": "<p>Build APIs</p>"},
    "qualifications": {"text": "<ul><li>Node.js</li><li>React</li></ul>"},
}}}


async def test_smartrecruiters_keeps_recent_tech_jobs_in_india():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if str(request.url).endswith("/postings/744"):
            return httpx.Response(200, json=SMARTRECRUITERS_DETAIL)
        return httpx.Response(200, json=SMARTRECRUITERS_LIST)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = CompanyBoardsSource(client, parse_boards("smartrecruiters:freshworks=Freshworks"))
        (job,) = await source.search(["Dev"], [])
        await source.search(["Dev"], [])
    assert (job.title, job.company, job.location) == ("Full Stack Developer", "Freshworks", "Bengaluru, India")
    assert job.url == "https://jobs.smartrecruiters.com/Freshworks/744"
    assert job.description.startswith("Node.js React Build APIs")  # requirements first
    assert "country=in" in requests[0]
    assert sum(u.endswith("/postings/744") for u in requests) == 1  # described once, then cached
    assert not any(u.endswith(("/postings/745", "/postings/746")) for u in requests)  # sales role, too old


def test_company_job_message_credits_the_company():
    job = make_job(source="company", company="Paytm", url="https://jobs.lever.co/paytm/a1", score=70)
    assert 'via <a href="https://jobs.lever.co/paytm/a1">Paytm careers</a>' in format_job(job, NOW, "Company careers")
