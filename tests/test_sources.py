"""Each source against simulated HTTP responses shaped like the real APIs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from tenacity import wait_none

from app.db.repositories import StateRepository
from app.sources import base
from app.sources.adzuna import AdzunaSource
from app.sources.base import SourceSkipped, describe_error, remote_region_ok, split_locations
from app.sources.jsearch import LAST_CALL_KEY, JSearchSource
from app.sources.remoteok import RemoteOKSource
from app.sources.remotive import RemotiveSource
from tests.fakes import FakeDB

NOW = datetime.now(UTC)


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(base, "wait_exponential", lambda **_: wait_none())


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ------------------------------------------------------------------ helpers


def test_split_locations_drops_remote_country_and_duplicates():
    assert split_locations(["Kolkata, India", "Remote", "Bengaluru", "kolkata"]) == ["Kolkata", "Bengaluru"]


@pytest.mark.parametrize(
    ("location", "ok"),
    [("Worldwide", True), ("", True), ("Asia", True), ("LATAM, Europe, USA, Canada, APAC", True),
     ("India only", True), ("US Only", False), ("Europe", False), ("Remote, Florida", False)],
)
def test_remote_region_ok(location, ok):
    assert remote_region_ok(location) is ok


def test_describe_error_never_includes_the_url():
    request = httpx.Request("GET", "https://api.adzuna.com/v1/api/jobs/in/search/1?app_key=SECRETKEY")
    error = httpx.HTTPStatusError("401", request=request, response=httpx.Response(401, request=request))
    assert describe_error(error) == "HTTP 401 (check the API key)"
    assert "SECRETKEY" not in describe_error(error)


# ------------------------------------------------------------------ Adzuna

ADZUNA_RESULT = {
    "id": "4567890123",
    "title": "<strong>Full Stack</strong> Developer",
    "company": {"display_name": "Acme Tech"},
    "location": {"display_name": "Kolkata, West Bengal", "area": ["India", "West Bengal", "Kolkata"]},
    "description": "Build <strong>Node.js</strong> APIs. 2-4 years.",
    "created": (NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "redirect_url": "https://www.adzuna.in/land/ad/4567890123",
    "salary_min": 1200000,
    "salary_max": 1800000,
    "salary_is_predicted": "1",
}


async def test_adzuna_parses_results_and_sends_expected_query():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"results": [ADZUNA_RESULT, {"id": "bad"}]})

    async with client_for(handler) as client:
        jobs = await AdzunaSource(client, "id", "key").search(["Full Stack Developer"], ["Kolkata, India"])

    assert len(jobs) == 1  # the incomplete result is dropped
    job = jobs[0]
    assert job.job_id == "adzuna:4567890123"
    assert job.title == "Full Stack Developer"
    assert job.company == "Acme Tech"
    assert job.location == "Kolkata, West Bengal"
    assert (job.salary_min, job.salary_max, job.currency, job.salary_predicted) == (1200000, 1800000, "INR", True)
    assert job.description == "Build Node.js APIs. 2-4 years."
    params = requests[0].url.params
    assert requests[0].url.path == "/v1/api/jobs/in/search/1"
    assert (params["what"], params["where"], params["max_days_old"], params["results_per_page"]) == (
        "Full Stack Developer", "Kolkata", "1", "50"
    )


async def test_adzuna_caps_calls_at_six_per_run():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"results": []})

    roles = ["A", "B", "C", "D", "E"]
    async with client_for(handler) as client:
        await AdzunaSource(client, "id", "key").search(roles, ["Kolkata", "Bengaluru", "Pune"])
    assert calls == 6


async def test_adzuna_without_keys_is_skipped_not_failed():
    async with client_for(lambda r: httpx.Response(500)) as client:
        with pytest.raises(SourceSkipped, match="ADZUNA_APP_ID"):
            await AdzunaSource(client, "", "").search(["Dev"], [])


async def test_adzuna_wrong_key_raises_http_error():
    async with client_for(lambda r: httpx.Response(401, json={"exception": "AUTH_FAIL"})) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await AdzunaSource(client, "id", "wrong").search(["Dev"], [])


async def test_adzuna_retries_server_errors():
    replies = iter([httpx.Response(503), httpx.Response(200, json={"results": [ADZUNA_RESULT]})])
    async with client_for(lambda r: next(replies)) as client:
        jobs = await AdzunaSource(client, "id", "key").search(["Dev"], [])
    assert len(jobs) == 1


# ------------------------------------------------------------------ Remotive

REMOTIVE_PAYLOAD = {
    "0-legal-notice": "Please link back to Remotive.",
    "jobs": [
        {
            "id": 2091045,
            "url": "https://remotive.com/remote-jobs/software-dev/full-stack-dev-2091045",
            "title": "Full Stack Developer",
            "company_name": "Unio Digital",
            "tags": ["react", "node"],
            "publication_date": (NOW - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%S"),
            "candidate_required_location": "Worldwide",
            "salary": "$40k - $60k",
            "description": "<p>React and <b>Node</b></p>",
        }
    ],
}


async def test_remotive_parses_and_respects_its_limits():
    state = StateRepository(FakeDB())
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=REMOTIVE_PAYLOAD)

    async with client_for(handler) as client:
        source = RemotiveSource(client, state)
        jobs = await source.search(["Dev"], [])
        job = jobs[0]
        assert (job.job_id, job.is_remote, job.salary_text, job.tags) == (
            "remotive:2091045", True, "$40k - $60k", ["react", "node"]
        )
        assert job.posted_at.tzinfo is not None  # naive Remotive dates are read as UTC
        assert job.url.startswith("https://remotive.com/")  # attribution link back

        with pytest.raises(SourceSkipped, match="min ago"):
            await source.search(["Dev"], [])  # within 4 hours of the last fetch

        await state.set("remotive:last_fetch_at", NOW - timedelta(hours=5))
        for _ in range(3):
            await state.increment_daily("remotive_fetches", NOW.date().isoformat())
        with pytest.raises(SourceSkipped, match="4 times today"):
            await source.search(["Dev"], [])
    assert calls == 1


# ------------------------------------------------------------------ RemoteOK

REMOTEOK_PAYLOAD = [
    {"last_updated": 1796641205, "legal": "Please link back to Remote OK."},
    {
        "id": "1138715",
        "epoch": int((NOW - timedelta(hours=26)).timestamp()),
        "company": "CFRA Research",
        "position": "Senior Node.js Engineer",
        "tags": ["node", "typescript"],
        "description": "<p>Node and TypeScript</p>",
        "location": "Worldwide",
        "salary_min": 80000,
        "salary_max": 0,
        "apply_url": "https://remoteOK.com/remote-jobs/short-link",
        "url": "https://remoteOK.com/remote-jobs/remote-senior-node-engineer-1138715",
    },
]


async def test_remoteok_skips_legal_item_uses_remoteok_url_and_caches():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=REMOTEOK_PAYLOAD)

    async with client_for(handler) as client:
        source = RemoteOKSource(client, StateRepository(FakeDB()))
        jobs = await source.search(["Dev"], [])
        await source.search(["Dev"], [])  # served from the 1-hour cache
    assert calls == 1
    assert len(jobs) == 1
    job = jobs[0]
    assert job.url == "https://remoteOK.com/remote-jobs/remote-senior-node-engineer-1138715"
    assert (job.salary_min, job.salary_max, job.currency) == (80000, None, "USD")
    assert job.title == "Senior Node.js Engineer"


# ------------------------------------------------------------------ JSearch

JSEARCH_ITEM = {
    "job_id": "Qn7Ux3MQ1wNNVJRmAAAAAA==",
    "job_title": "React Developer",
    "employer_name": "Beta Labs",
    "job_publisher": "LinkedIn",
    "job_city": "Bengaluru",
    "job_state": "Karnataka",
    "job_country": "IN",
    "job_is_remote": False,
    "job_description": "React, Redux. Interested candidates can share their CV at talent@betalabs.in",
    "job_apply_link": "https://www.linkedin.com/jobs/view/123",
    "apply_options": [
        {"publisher": "LinkedIn", "apply_link": "https://www.linkedin.com/jobs/view/123"},
        {"publisher": "Naukri.com", "apply_link": "https://www.naukri.com/job-listings-456"},
        {"publisher": "Bad", "apply_link": "javascript:alert(1)"},
    ],
    "job_posted_at_datetime_utc": (NOW - timedelta(hours=1)).isoformat(),
}


def jsearch(client, key="rapid-key", db=None, **limits):
    return JSearchSource(client, key, StateRepository(db or FakeDB()), **limits)


async def test_jsearch_parses_links_publisher_and_recruiter_email():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"status": "OK", "data": [JSEARCH_ITEM, {"job_title": "no id"}]})

    async with client_for(handler) as client:
        (job,) = await jsearch(client).search(["React Developer", "Node.js Developer"], ["Bengaluru"])
    assert len(seen) == 1  # one role per run: the free plan has 200 requests a month
    assert seen[0].headers["X-RapidAPI-Key"] == "rapid-key"
    assert seen[0].url.params["query"] == "React Developer jobs in India"
    assert seen[0].url.params["date_posted"] == "3days" and seen[0].url.params["country"] == "in"
    assert job.location == "Bengaluru, Karnataka, IN"
    assert job.publisher == "LinkedIn" and job.url == "https://www.linkedin.com/jobs/view/123"
    assert [(link.publisher, link.url) for link in job.apply_links] == [
        ("LinkedIn", "https://www.linkedin.com/jobs/view/123"),
        ("Naukri.com", "https://www.naukri.com/job-listings-456"),
    ]  # the javascript: link is dropped
    assert job.apply_email == "talent@betalabs.in"


async def test_jsearch_rotates_roles_and_stays_inside_the_free_plan():
    queries: list[str] = []

    def handler(request):
        queries.append(request.url.params["query"])
        return httpx.Response(200, json={"data": []})

    db = FakeDB()
    roles = ["MERN Developer", "Python Developer", "React.js Developer"]
    async with client_for(handler) as client:
        source = jsearch(client, db=db, monthly_limit=100, daily_limit=4)
        for _ in range(4):
            await StateRepository(db).set(LAST_CALL_KEY, NOW - timedelta(hours=5))  # the spacing has passed
            await source.search(roles, [])
        with pytest.raises(SourceSkipped, match="today's share"):
            await source.search(roles, [])
    assert [q.removesuffix(" jobs in India") for q in queries] == [*roles, "MERN Developer"]
    assert await source.usage() == (4, 4)

    async with client_for(handler) as client:
        with pytest.raises(SourceSkipped, match="this month"):
            await jsearch(client, db=db, monthly_limit=4, daily_limit=10).search(roles, [])
    assert len(queries) == 4  # no request once a budget is used up


async def test_jsearch_spreads_its_daily_share_over_the_day():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"data": []})

    db = FakeDB()
    async with client_for(handler) as client:
        source = jsearch(client, db=db, daily_limit=4)  # 16 waking hours / 4 = one search every 4 hours
        await source.search(["Dev"], [])
        with pytest.raises(SourceSkipped, match="next search at"):
            await source.search(["Dev"], [])
        await StateRepository(db).set(LAST_CALL_KEY, NOW - timedelta(hours=4, minutes=1))
        await source.search(["Dev"], [])
    assert calls == 2


async def test_jsearch_rapidapi_limit_is_a_skip_not_a_failure():
    async with client_for(lambda r: httpx.Response(429, json={"message": "quota"})) as client:
        with pytest.raises(SourceSkipped, match="limit"):
            await jsearch(client).search(["Dev"], [])


async def test_jsearch_without_key_is_skipped():
    async with client_for(lambda r: httpx.Response(200)) as client:
        with pytest.raises(SourceSkipped):
            await jsearch(client, key="").search(["Dev"], [])
