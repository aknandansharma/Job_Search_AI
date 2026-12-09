"""Phase 3: scheduled job alerts, quiet hours and /alerts (FR-12, FR-13)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from telegram import Chat, Message, Update

from app.bot import delivery, handlers_jobs
from app.bot.formatters import format_interval
from app.scheduler import jobs as scheduler
from app.services.container import SERVICES_KEY
from tests.conftest import OWNER_CHAT_ID
from tests.fakes import FakeSource, make_job, make_services

IST = ZoneInfo("Asia/Kolkata")


class FakeJobQueue:
    def __init__(self) -> None:
        self.jobs: list[SimpleNamespace] = []

    def run_once(self, callback, when, name=None):
        next_t = when if isinstance(when, datetime) else datetime.now(UTC) + timedelta(seconds=when)
        self.jobs.append(SimpleNamespace(callback=callback, name=name, next_t=next_t))

    def run_repeating(self, callback, interval, first, name=None):
        self.jobs.append(SimpleNamespace(callback=callback, name=name, interval=interval,
                                         next_t=datetime.now(UTC) + timedelta(seconds=first)))

    def get_jobs_by_name(self, name):
        return tuple(j for j in self.jobs if j.name == name)


def make_context(services, args=None):
    return SimpleNamespace(
        application=SimpleNamespace(bot_data={SERVICES_KEY: services}),
        bot=AsyncMock(),
        job_queue=FakeJobQueue(),
        args=args or [],
    )


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 8, hour, minute, tzinfo=IST)


@pytest.fixture(autouse=True)
def no_send_gap(monkeypatch):
    monkeypatch.setattr(delivery, "SEND_GAP_SECONDS", 0)


@pytest.fixture
def daytime(monkeypatch):
    monkeypatch.setattr(scheduler, "local_now", lambda tz: at(14).astimezone(tz))


async def services_with_profile(jobs=None, **profile):
    source = FakeSource("adzuna", jobs=jobs if jobs is not None else [make_job(source_id="1"), make_job(source_id="2", company="Beta")])
    services = make_services(sources=[source])
    await services.profiles.set_roles(OWNER_CHAT_ID, ["Full Stack Developer"])
    await services.profiles.set_skills(OWNER_CHAT_ID, ["Node.js", "React.js"])
    if "alerts_enabled" in profile:
        await services.profiles.set_alerts(OWNER_CHAT_ID, profile["alerts_enabled"])
    return services, source


# ------------------------------------------------------------------ quiet hours


@pytest.mark.parametrize(
    ("hour", "minute", "quiet"),
    [(22, 59, False), (23, 0, True), (3, 0, True), (6, 59, True), (7, 0, False), (14, 0, False)],
)
def test_quiet_hours_wrap_past_midnight(hour, minute, quiet):
    assert scheduler.in_quiet_hours(at(hour, minute), 23, 7) is quiet


def test_quiet_hours_inside_one_day_and_off_when_equal():
    assert scheduler.in_quiet_hours(at(1), 1, 5)
    assert not scheduler.in_quiet_hours(at(5), 1, 5)
    assert not scheduler.in_quiet_hours(at(3), 0, 0)


def test_quiet_hours_end_is_the_next_morning():
    assert scheduler.quiet_hours_end(at(23, 30), 7) == datetime(2026, 12, 9, 7, 0, tzinfo=IST)
    assert scheduler.quiet_hours_end(at(3), 7) == at(7)


def test_interval_text():
    assert format_interval(6) == "6 hours"
    assert format_interval(1) == "1 hour"
    assert format_interval(1 / 60) == "1 minute"


# ------------------------------------------------------------------ the alert task


async def test_alert_sends_new_jobs_once(daytime):
    services, _ = await services_with_profile()
    context = make_context(services)

    await scheduler.job_alert_task(context)
    texts = [c.kwargs["text"] for c in context.bot.send_message.await_args_list]
    assert texts[0].startswith("🔔 <b>Job alert:</b> 2 new matches")
    assert len(texts) == 3  # header + two jobs
    assert all(c.kwargs["chat_id"] == OWNER_CHAT_ID for c in context.bot.send_message.await_args_list)

    await scheduler.job_alert_task(context)
    assert context.bot.send_message.await_count == 3  # FR-13: nothing sent twice, not even a header


async def test_alerts_off_does_not_search(daytime):
    services, source = await services_with_profile(alerts_enabled=False)
    context = make_context(services)
    await scheduler.job_alert_task(context)
    assert source.calls == 0
    context.bot.send_message.assert_not_called()


async def test_no_profile_does_nothing(daytime):
    context = make_context(make_services())
    await scheduler.job_alert_task(context)
    context.bot.send_message.assert_not_called()


async def test_quiet_hours_move_the_alert_to_the_morning(monkeypatch):
    monkeypatch.setattr(scheduler, "local_now", lambda tz: at(23, 30))
    services, source = await services_with_profile()
    context = make_context(services)

    await scheduler.job_alert_task(context)
    await scheduler.job_alert_task(context)  # a second night-time run must not add another morning run
    assert source.calls == 0
    context.bot.send_message.assert_not_called()
    morning = context.job_queue.get_jobs_by_name(scheduler.MORNING_ALERTS)
    assert len(morning) == 1
    assert morning[0].next_t == datetime(2026, 12, 9, 7, 0, tzinfo=IST)


def test_next_alert_waits_for_the_end_of_quiet_hours():
    settings = make_services().settings
    queue = FakeJobQueue()
    queue.run_once(None, when=at(2), name=scheduler.JOB_ALERTS)
    assert scheduler.next_alert_time(queue, settings) == at(7)
    queue.run_once(None, when=at(1), name=scheduler.ALERTS_NOW)
    assert scheduler.next_alert_time(queue, settings) == at(7)
    assert scheduler.next_alert_time(FakeJobQueue(), settings) is None


def test_schedule_registers_the_repeating_alert():
    settings = make_services().settings
    queue = FakeJobQueue()
    scheduler.schedule(SimpleNamespace(job_queue=queue), settings)
    (job,) = queue.get_jobs_by_name(scheduler.JOB_ALERTS)
    assert job.interval == settings.job_search_interval_hours * 3600


# ------------------------------------------------------------------ /alerts


def command(text: str) -> Update:
    message = Message(message_id=1, date=datetime.now(UTC), chat=Chat(id=OWNER_CHAT_ID, type=Chat.PRIVATE), text=text)
    return Update(update_id=1, message=message)


@pytest.fixture
def replies(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(Message, "reply_text", mock)
    return mock


async def test_alerts_off_and_on(replies):
    services, _ = await services_with_profile()
    context = make_context(services, ["off"])
    await handlers_jobs.alerts_command(command("/alerts off"), context)
    assert (await services.profiles.get()).alerts_enabled is False
    assert "now <b>off</b>" in replies.call_args.args[0]
    assert context.job_queue.jobs == []

    context.args = ["on"]
    await handlers_jobs.alerts_command(command("/alerts on"), context)
    assert (await services.profiles.get()).alerts_enabled is True
    assert "now <b>on</b>" in replies.call_args.args[0]
    assert len(context.job_queue.get_jobs_by_name(scheduler.ALERTS_NOW)) == 1  # first alert comes right away


async def test_alerts_status_and_bad_argument(replies):
    services, _ = await services_with_profile()
    context = make_context(services)
    await handlers_jobs.alerts_command(command("/alerts"), context)
    text = replies.call_args.args[0]
    assert "Job alerts are <b>on</b>" in text and "every 30 minutes" in text and "23:00–07:00" in text

    context.args = ["maybe"]
    await handlers_jobs.alerts_command(command("/alerts maybe"), context)
    assert replies.call_args.args[0].startswith("Use /alerts on or /alerts off")


async def test_alerts_on_without_roles_warns(replies):
    services = make_services()
    context = make_context(services, ["on"])
    await handlers_jobs.alerts_command(command("/alerts on"), context)
    assert "Set your target roles first" in replies.call_args.args[0]
    assert context.job_queue.jobs == []
