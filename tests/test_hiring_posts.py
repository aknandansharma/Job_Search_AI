"""LinkedIn hiring posts (Tavily web search) and hiring posts pasted into the chat."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from telegram import Chat, Message, Update

from app.bot import handlers_jobs
from app.bot.formatters import format_job, job_keyboard
from app.db.repositories import StateRepository
from app.models.job import PASTED_SOURCE, POST_SOURCE, JobStatus
from app.services.container import SERVICES_KEY
from app.sources.base import SourceSkipped
from app.sources.hiring_posts import (
    LAST_CALL_KEY,
    LinkedInPostsSource,
    find_company,
    find_location,
    find_role,
    looks_like_hiring_post,
    pasted_job,
    post_time,
    poster_name,
)
from tests.conftest import OWNER_CHAT_ID
from tests.fakes import FakeDB, make_services

NOW = datetime.now(UTC)


def activity_id(at: datetime) -> int:
    """A LinkedIn post id published at `at` (the time sits in the id's high bits)."""
    return (int(at.timestamp() * 1000) << 22) | 12345


def post_url(slug: str, at: datetime) -> str:
    return f"https://www.linkedin.com/posts/{slug}_hiring-activity-{activity_id(at)}-AbCd"


# ------------------------------------------------------------------ reading a post


@pytest.mark.parametrize(
    ("text", "role", "company", "place"),
    [
        ("🚀 WE ARE HIRING | Node.js + React Developer. Location: Pune, India. Share your CV at hr@acme.in",
         "Node.js + React Developer", "", ("Pune, India", False)),
        ("SIEMENS IS HIRING | FULL-STACK DEVELOPER 💼JOB DETAILS -Position: Full-Stack Developer "
         "-Location: Noida, Uttar Pradesh, India -Experience: 4–9 Years", "Full-Stack Developer", "Siemens",
         ("Noida, Uttar Pradesh, India", False)),
        ("REZIFI IS HIRING 🏢 Company: Rezifi 💼 Role: Full Stack Software Engineer 📍 Location: Remote, India "
         "💰 Salary: ₹12–15 LPA", "Full Stack Software Engineer", "Rezifi", ("Remote, India", True)),
        ("We are hiring!! Looking for a React Developer (2-4 yrs) in Bengaluru. Send resume to jobs@beta.io",
         "React Developer", "", ("Bengaluru", False)),
        ("Deutsche Bank is hiring Full Stack Engineers in Bengaluru!", "Full Stack Engineers", "Deutsche Bank",
         ("Bengaluru", False)),
        ("Kanerika Inc. is hiring a Java Full Stack Developer. Location: Hyderabad For more information visit",
         "Java Full Stack Developer", "Kanerika Inc", ("Hyderabad", False)),
        ("𝗪𝗲 𝗮𝗿𝗲 𝗵𝗶𝗿𝗶𝗻𝗴 a 𝗠𝗘𝗥𝗡 𝗦𝘁𝗮𝗰𝗸 𝗗𝗲𝘃𝗲𝗹𝗼𝗽𝗲𝗿 in Gurugram (Hybrid)",  # LinkedIn's bold letters
         "MERN Stack Developer", "", ("Gurugram", False)),  # hybrid is not remote
    ],
)
def test_reads_role_company_and_place(text, role, company, place):
    from app.sources.hiring_posts import clean_text

    text = clean_text(text)
    assert (find_role(text), find_company(text), find_location(text)) == (role, company, place)


def test_job_seekers_and_non_tech_roles_are_not_hiring_posts():
    assert not looks_like_hiring_post("#OpenToWork I'm a Full Stack Developer looking for a new role")
    assert find_role("We are hiring a Sales Manager in Mumbai") == ""


def test_post_time_and_poster_come_from_the_link():
    at = NOW.replace(microsecond=0) - timedelta(hours=3)
    url = post_url("pooja-sharma-a81046270", at)
    assert abs((post_time(url) - at).total_seconds()) < 1
    assert poster_name(url) == "Pooja Sharma"
    assert post_time("https://www.linkedin.com/posts/someone_hiring") is None


# ------------------------------------------------------------------ the Tavily source


def tavily_handler(results, calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        assert request.headers["Authorization"] == "Bearer tvly-test"
        return httpx.Response(200, json={"results": results})
    return handler


RESULTS = [
    {"url": post_url("asha-rao-1a2b3c", NOW - timedelta(hours=5)) + "?utm_source=share",
     "content": "Acme Tech is hiring a Full Stack Developer (Node.js, React) in Bengaluru. Share your CV at "
                "careers@acmetech.in", "raw_content": ""},
    {"url": post_url("old-post-9z", NOW - timedelta(days=6)),  # 6 days: still listed (posts are kept for 7)
     "content": "We are hiring a Node.js Developer in Pune, India", "raw_content": ""},
    {"url": "https://www.linkedin.com/jobs/view/123", "content": "Node.js Developer, India. We are hiring"},
    {"url": post_url("seeker-x1", NOW), "content": "#OpenToWork Full Stack Developer, India, hiring managers DM me"},
    {"url": post_url("us-recruiter-q9", NOW), "content": "We are hiring a React Developer in Austin, Texas"},
]


async def test_source_turns_posts_into_jobs():
    calls: list[dict] = []
    state = StateRepository(FakeDB())
    async with httpx.AsyncClient(transport=httpx.MockTransport(tavily_handler(RESULTS, calls))) as client:
        jobs = await LinkedInPostsSource(client, "tvly-test", state).search(["Full Stack Developer", "MERN"], [])
    assert calls[0]["query"] == "site:linkedin.com/posts hiring Full Stack Developer India"
    assert calls[0]["time_range"] == "week" and calls[0]["include_raw_content"] == "text"
    assert [j.title for j in jobs] == ["Full Stack Developer", "Node.js Developer"]  # no job page, seeker, Texas
    job = jobs[0]
    assert job.source == POST_SOURCE and job.company == "Acme Tech" and job.location == "Bengaluru"
    assert job.apply_email == "careers@acmetech.in" and "?" not in job.url
    assert abs((job.posted_at - (NOW - timedelta(hours=5))).total_seconds()) < 1

    text = format_job(job, NOW, "LinkedIn posts")
    assert ">LinkedIn post</a> by Asha Rao" in text and "💬 <i>Acme Tech is hiring" in text
    rows = job_keyboard(job).inline_keyboard
    assert rows[0][0].text.startswith("📧 Apply by email") and rows[1][0].text == "💬 Open the LinkedIn post ↗"


async def test_source_rotates_roles_and_spreads_its_budget():
    calls: list[dict] = []
    db = FakeDB()
    async with httpx.AsyncClient(transport=httpx.MockTransport(tavily_handler([], calls))) as client:
        source = LinkedInPostsSource(client, "tvly-test", StateRepository(db), daily_limit=2, monthly_limit=100)
        await source.search(["A Developer", "B Developer"], [])
        with pytest.raises(SourceSkipped, match="next search at"):
            await source.search(["A Developer", "B Developer"], [])
        await StateRepository(db).set(LAST_CALL_KEY, NOW - timedelta(hours=9))
        await source.search(["A Developer", "B Developer"], [])
        await StateRepository(db).set(LAST_CALL_KEY, NOW - timedelta(hours=9))
        with pytest.raises(SourceSkipped, match="today's share"):
            await source.search(["A Developer", "B Developer"], [])
    assert [c["query"].split(" hiring ")[1] for c in calls] == ["A Developer India", "B Developer India"]


async def test_source_without_key_or_over_the_plan_is_skipped():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(432))) as client:
        with pytest.raises(SourceSkipped, match="TAVILY_API_KEY"):
            await LinkedInPostsSource(client, "", StateRepository(FakeDB())).search(["Dev"], [])
        with pytest.raises(SourceSkipped, match="limit"):
            await LinkedInPostsSource(client, "tvly-test", StateRepository(FakeDB())).search(["Dev"], [])


# ------------------------------------------------------------------ pasting a post


PASTED = (
    "🚀 We're Hiring: MERN Stack Developer\n📍 Location: Pune (Hybrid)\n🧑‍💻 Experience: 2-5 years\n"
    "Skills: Node.js, React.js, MongoDB, Express\n📩 Interested candidates can share their resume at "
    "talent@betalabs.in\nhttps://www.linkedin.com/posts/ravi-k-77x_hiring-activity-7536302031834292224-AbCd"
)


def test_pasted_post_becomes_a_job():
    job = pasted_job(PASTED, NOW)
    assert job.source == PASTED_SOURCE and job.title == "MERN Stack Developer"
    assert (job.location, job.is_remote) == ("Pune (Hybrid)", False)
    assert job.apply_email == "talent@betalabs.in"
    assert job.url.startswith("https://www.linkedin.com/posts/ravi-k-77x_hiring-activity-")
    no_link = pasted_job("We are hiring a Python Developer in Kochi. Mail your CV to hr@kochisoft.in", NOW)
    assert no_link.url == "" and no_link.apply_email == "hr@kochisoft.in"
    assert [b.text for b in job_keyboard(no_link).inline_keyboard[0]] == ["📧 Apply by email (resume attached)"]
    assert pasted_job("Great talk today about hiring trends!", NOW) is None  # no role in it


def pasted_update(text: str) -> Update:
    message = Message(message_id=9, date=NOW, chat=Chat(id=OWNER_CHAT_ID, type=Chat.PRIVATE), text=text)
    return Update(update_id=3, message=message)


async def test_pasting_a_post_sends_a_job_card(monkeypatch):
    services = make_services()
    await services.profiles.set_roles(OWNER_CHAT_ID, ["MERN Stack Developer"])
    await services.profiles.set_skills(OWNER_CHAT_ID, ["Node.js", "React.js", "MongoDB"])
    reply = AsyncMock()
    monkeypatch.setattr(Message, "reply_text", reply)
    bot = AsyncMock()
    context = SimpleNamespace(application=SimpleNamespace(bot_data={SERVICES_KEY: services}), bot=bot,
                              job_queue=MagicMock())

    update = pasted_update(PASTED)
    assert handlers_jobs.HIRING_POST.check_update(update)
    await handlers_jobs.pasted_post(update, context)
    card = bot.send_message.await_args.kwargs
    assert "MERN Stack Developer" in card["text"] and "talent@betalabs.in" in card["text"]
    assert "a post you shared" in card["text"]
    stored = await services.jobs.get_by_fingerprint(pasted_job(PASTED, NOW).fingerprint)
    assert stored.status == JobStatus.SENT and stored.score >= 80

    await handlers_jobs.pasted_post(pasted_update("We are hiring a React Developer in Pune. DM me for details."),
                                    context)
    assert "no email address or link" in reply.await_args.args[0]
    assert not handlers_jobs.HIRING_POST.check_update(pasted_update("hi"))
