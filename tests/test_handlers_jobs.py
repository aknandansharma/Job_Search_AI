"""Job messages (section 9.1), /jobs, /saved and the status buttons, with Telegram faked."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import CallbackQuery, Chat, Message, Update, User

from app.bot import delivery, handlers_jobs
from app.bot.formatters import format_age, format_job, format_salary, format_saved, format_search_summary, job_keyboard
from app.models.job import JobStatus
from app.services.container import SERVICES_KEY
from app.services.job_search import SearchOutcome, SourceReport
from tests.conftest import OWNER_CHAT_ID, STRANGER_CHAT_ID
from tests.fakes import FakeSource, make_job, make_services

NOW = datetime.now(UTC)


# ------------------------------------------------------------------ formatting


def test_job_message_matches_the_guide_layout():
    job = make_job(score=92, matched_skills=["Node.js", "React.js"], salary_min=1_200_000, salary_max=1_800_000,
                   currency="INR", posted_at=NOW - timedelta(hours=5), location="Bengaluru, Karnataka")
    text = format_job(job, NOW, "Adzuna")
    assert text.splitlines() == [
        "🟢 <b>92% match</b> · Full Stack Developer",
        "🏢 Acme Tech · 📍 Bengaluru, Karnataka",
        '💰 ₹12–18 LPA · 🕒 posted 5h ago · via <a href="https://www.adzuna.in">Adzuna</a>',
        "Skills matched: Node.js, React.js",
    ]


def test_job_message_escapes_html_and_links_back_to_remoteok():
    job = make_job(source="remoteok", title="Dev <script>", is_remote=True, location="Worldwide",
                   url="https://remoteOK.com/remote-jobs/x-1", score=50)
    text = format_job(job, NOW, "Remote OK")
    assert "Dev &lt;script&gt;" in text
    assert "📍 Remote (Worldwide)" in text
    assert 'via <a href="https://remoteOK.com/remote-jobs/x-1">Remote OK</a>' in text
    assert text.startswith("🟠")


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"salary_min": 1_200_000, "salary_max": 1_800_000, "currency": "INR"}, "₹12–18 LPA"),
        ({"salary_min": 650_000, "currency": "INR", "salary_predicted": True}, "≈₹6.5 LPA"),
        ({"salary_min": 80_000, "salary_max": 97_000, "currency": "USD"}, "$80k–97k"),
        ({"salary_text": "$40k - $60k <b>"}, "$40k - $60k &lt;b&gt;"),
        ({}, None),
    ],
)
def test_format_salary(fields, expected):
    assert format_salary(make_job(**fields)) == expected


@pytest.mark.parametrize(("hours", "expected"), [(0, "just now"), (0.5, "30m ago"), (5, "5h ago"), (50, "2d ago")])
def test_format_age(hours, expected):
    assert format_age(NOW - timedelta(hours=hours), NOW) == expected


def test_keyboard_has_open_link_and_short_callbacks_marking_current_status():
    job = make_job(status=JobStatus.SAVED)
    keyboard = job_keyboard(job).inline_keyboard
    assert keyboard[0][0].url == job.url
    labels = [b.text for b in keyboard[1]]
    assert labels == ["⭐ Save ✓", "👎 Not relevant", "✅ Applied"]
    for button in keyboard[1]:
        assert len(button.callback_data.encode()) <= 64


def test_summary_reports_counts_failures_and_skips():
    outcome = SearchOutcome(
        reports=[SourceReport("Adzuna", skipped="add keys"), SourceReport("Remotive", error="HTTP 503"),
                 SourceReport("Remote OK", count=4)],
        stored_new=4, jobs=[make_job()], more_available=2,
    )
    text = format_search_summary(outcome, 40)
    assert "Fresh jobs found: Remote OK 4" in text
    assert "⏭ Adzuna: add keys" in text
    assert "⚠️ Remotive failed: HTTP 503" in text
    assert "Showing 1 new match (score ≥ 40)" in text
    assert "2 more waiting" in text


def test_saved_list():
    assert "No saved jobs yet" in format_saved([])
    text = format_saved([make_job(score=88)])
    assert '1. <a href="https://www.adzuna.in/land/ad/1">Full Stack Developer</a> · Acme Tech · Kolkata · 88%' in text


# ------------------------------------------------------------------ handlers


@pytest.fixture
def status_message():
    return SimpleNamespace(edit_text=AsyncMock())


@pytest.fixture
def replies(monkeypatch, status_message):
    mock = AsyncMock(return_value=status_message)
    monkeypatch.setattr(Message, "reply_text", mock)
    monkeypatch.setattr(delivery, "SEND_GAP_SECONDS", 0)
    return mock


def make_context(services):
    return SimpleNamespace(application=SimpleNamespace(bot_data={SERVICES_KEY: services}), bot=AsyncMock())


def command(text: str, chat_id: int = OWNER_CHAT_ID) -> Update:
    message = Message(message_id=1, date=NOW, chat=Chat(id=chat_id, type=Chat.PRIVATE), text=text)
    return Update(update_id=1, message=message)


def button(data: str, chat_id: int = OWNER_CHAT_ID) -> Update:
    message = Message(message_id=2, date=NOW, chat=Chat(id=chat_id, type=Chat.PRIVATE), text="job")
    query = CallbackQuery(id="q1", from_user=User(id=chat_id, first_name="T", is_bot=False),
                          chat_instance="c", data=data, message=message)
    return Update(update_id=2, callback_query=query)


async def test_jobs_without_profile_asks_for_roles(replies):
    context = make_context(make_services())
    await handlers_jobs.jobs_command(command("/jobs"), context)
    assert "target roles" in replies.call_args.args[0]
    context.bot.send_message.assert_not_called()


async def test_jobs_sends_each_match_once(replies, status_message):
    source = FakeSource("adzuna", jobs=[make_job(source_id="1"), make_job(source_id="2", company="Beta")])
    services = make_services(sources=[source])
    await services.profiles.set_roles(OWNER_CHAT_ID, ["Full Stack Developer"])
    await services.profiles.set_skills(OWNER_CHAT_ID, ["Node.js", "React.js"])
    context = make_context(services)

    await handlers_jobs.jobs_command(command("/jobs"), context)
    assert "Showing 2 new matches" in status_message.edit_text.call_args.args[0]
    assert context.bot.send_message.await_count == 2
    first = context.bot.send_message.await_args_list[0].kwargs
    assert first["chat_id"] == OWNER_CHAT_ID and "match" in first["text"]

    await handlers_jobs.jobs_command(command("/jobs"), context)
    assert context.bot.send_message.await_count == 3  # no job card repeated, only the job list
    assert "No new matching jobs" in status_message.edit_text.call_args.args[0]
    job_list = context.bot.send_message.await_args.kwargs
    assert "Your best matches" in job_list["text"]
    assert [b.text for b in job_list["reply_markup"].inline_keyboard[0]] == ["1", "2"]


async def test_buttons_update_status_and_saved_lists_it(replies, monkeypatch):
    answer, edit_markup = AsyncMock(), AsyncMock()
    monkeypatch.setattr(CallbackQuery, "answer", answer)
    monkeypatch.setattr(CallbackQuery, "edit_message_reply_markup", edit_markup)
    services = make_services()
    job = make_job()
    await services.jobs.insert_new([job])
    context = make_context(services)

    await handlers_jobs.job_button(button(f"job:s:{job.fingerprint}"), context)
    assert answer.call_args.args[0].startswith("Saved")
    assert edit_markup.call_args.kwargs["reply_markup"].inline_keyboard[1][0].text == "⭐ Save ✓"

    await handlers_jobs.saved_command(command("/saved"), context)
    assert "Full Stack Developer" in replies.call_args.args[0]

    await handlers_jobs.job_button(button(f"job:a:{job.fingerprint}"), context)
    assert (await services.jobs.list_by_status(JobStatus.APPLIED))[0].job_id == job.job_id


async def test_buttons_from_strangers_are_ignored(replies, monkeypatch):
    answer = AsyncMock()
    monkeypatch.setattr(CallbackQuery, "answer", answer)
    services = make_services()
    job = make_job()
    await services.jobs.insert_new([job])
    await handlers_jobs.job_button(button(f"job:s:{job.fingerprint}", chat_id=STRANGER_CHAT_ID), make_context(services))
    answer.assert_not_called()
    assert await services.jobs.list_by_status(JobStatus.SAVED) == []
