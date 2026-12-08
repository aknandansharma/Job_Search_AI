"""Scheduled tasks on PTB's JobQueue (section 10.8): job alerts (Phase 3) and the inbox check (Phase 4)."""

from __future__ import annotations

import imaplib
import logging
from datetime import UTC, datetime, timedelta, tzinfo

from telegram.ext import Application, ContextTypes, JobQueue

from app.bot import delivery
from app.bot.formatters import format_alert_header
from app.config import Settings
from app.services.container import get_services
from app.services.mail_reader import MailAuthError

logger = logging.getLogger(__name__)

JOB_ALERTS = "job_alerts"
MAIL_CHECK = "mail_check"
MAIL_CHECK_NOW = "mail_check_now"
FIRST_MAIL_CHECK_SECONDS = 30
MAIL_AUTH_NOTIFIED_KEY = "mail_auth_error_notified"
MORNING_ALERTS = "job_alerts_morning"
ALERTS_NOW = "job_alerts_now"
FIRST_JOB_RUN_SECONDS = 60
MIN_INTERVAL_SECONDS = 60
LAST_ALERT_KEY = "last_alert_run"


# ------------------------------------------------------------------ quiet hours


def local_now(tz: tzinfo) -> datetime:
    return datetime.now(tz)


def in_quiet_hours(local: datetime, start: int, end: int) -> bool:
    """True between start:00 and end:00 local time. Equal hours turn quiet hours off."""
    if start == end:
        return False
    if start > end:  # wraps past midnight, e.g. 23:00-07:00
        return local.hour >= start or local.hour < end
    return start <= local.hour < end


def quiet_hours_end(local: datetime, end: int) -> datetime:
    """The next end:00 after `local`, in the same timezone."""
    candidate = local.replace(hour=end, minute=0, second=0, microsecond=0)
    return candidate if candidate > local else candidate + timedelta(days=1)


# ------------------------------------------------------------------ job alerts (Phase 3)


async def job_alert_task(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Search, then send only jobs not sent before (FR-13). At night the run moves to the morning."""
    services = get_services(context)
    settings = services.settings
    profile = await services.profiles.get()
    if profile is None or not profile.primary_roles:
        logger.info("Job alert skipped: no profile or target roles yet")
        return
    if not profile.alerts_enabled:
        return

    local = local_now(settings.tz)
    if in_quiet_hours(local, settings.quiet_hours_start, settings.quiet_hours_end):
        if not context.job_queue.get_jobs_by_name(MORNING_ALERTS):
            when = quiet_hours_end(local, settings.quiet_hours_end)
            context.job_queue.run_once(job_alert_task, when=when, name=MORNING_ALERTS)
            logger.info("Quiet hours: job alert moved to %s", when.strftime("%H:%M"))
        return

    outcome = await services.job_search.find_new_jobs(profile)
    await services.state.set(LAST_ALERT_KEY, datetime.now(UTC))
    if not outcome.jobs:
        logger.info("Job alert: no new matches")
        return
    chat_id = settings.allowed_chat_id
    await delivery.send_message(
        context.bot, chat_id=chat_id, text=format_alert_header(outcome, services.job_search.min_score)
    )
    sent = await delivery.send_jobs(context.bot, chat_id, outcome.jobs, services)
    logger.info("Job alert: sent %d new jobs", sent)


def alert_interval_seconds(settings: Settings) -> float:
    return max(MIN_INTERVAL_SECONDS, settings.job_search_interval_hours * 3600)


def run_alert_soon(job_queue: JobQueue, delay_seconds: float = 5) -> None:
    """Used by /alerts on, so you don't wait hours for the first alert."""
    if not job_queue.get_jobs_by_name(ALERTS_NOW):
        job_queue.run_once(job_alert_task, when=delay_seconds, name=ALERTS_NOW)


def next_alert_time(job_queue: JobQueue, settings: Settings) -> datetime | None:
    """When the next alert can actually be sent (after quiet hours), in local time."""
    names = (ALERTS_NOW, MORNING_ALERTS, JOB_ALERTS)
    times = [job.next_t for name in names for job in job_queue.get_jobs_by_name(name) if job.next_t]
    if not times:
        return None
    local = min(times).astimezone(settings.tz)
    if in_quiet_hours(local, settings.quiet_hours_start, settings.quiet_hours_end):
        return quiet_hours_end(local, settings.quiet_hours_end)
    return local


# ------------------------------------------------------------------ inbox check (Phase 4)


async def mail_check_task(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Check Gmail for new recruiter mail and alert about the important ones (FR-14 to FR-16)."""
    services = get_services(context)
    if services.mail_watcher is None:
        return
    profile = await services.profiles.get()
    if profile is not None and not profile.mail_enabled:
        return
    settings = services.settings
    try:
        alerts = await services.mail_watcher.check(profile)
    except MailAuthError as exc:
        logger.warning("Mail check: %s", exc)
        if not await services.state.get(MAIL_AUTH_NOTIFIED_KEY):  # tell you once, not every 15 minutes
            await delivery.send_message(
                context.bot,
                chat_id=settings.allowed_chat_id,
                text="⚠️ Gmail rejected my login. Check GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env "
                "(the app password is 16 letters from myaccount.google.com/apppasswords) and restart me.",
            )
            await services.state.set(MAIL_AUTH_NOTIFIED_KEY, True)
        return
    except (OSError, imaplib.IMAP4.error) as exc:  # network trouble: the next check tries again
        logger.warning("Mail check failed: %s", type(exc).__name__)
        return
    if await services.state.get(MAIL_AUTH_NOTIFIED_KEY):
        await services.state.set(MAIL_AUTH_NOTIFIED_KEY, False)
    if alerts:
        quiet = in_quiet_hours(local_now(settings.tz), settings.quiet_hours_start, settings.quiet_hours_end)
        await delivery.send_mail_alerts(context.bot, settings.allowed_chat_id, alerts, services, silent=quiet)


def run_mail_check_soon(job_queue: JobQueue, delay_seconds: float = 3) -> None:
    if not job_queue.get_jobs_by_name(MAIL_CHECK_NOW):
        job_queue.run_once(mail_check_task, when=delay_seconds, name=MAIL_CHECK_NOW)


# ------------------------------------------------------------------ registration


def schedule(application: Application, settings: Settings) -> None:
    job_queue = application.job_queue
    if job_queue is None:
        raise RuntimeError('JobQueue missing: install "python-telegram-bot[job-queue]" (see requirements.txt)')
    job_queue.run_repeating(
        job_alert_task,
        interval=alert_interval_seconds(settings),
        first=FIRST_JOB_RUN_SECONDS,
        name=JOB_ALERTS,
    )
    logger.info("Job alerts scheduled every %g hours", settings.job_search_interval_hours)
    if settings.gmail_configured:
        job_queue.run_repeating(
            mail_check_task,
            interval=max(MIN_INTERVAL_SECONDS, settings.mail_check_minutes * 60),
            first=FIRST_MAIL_CHECK_SECONDS,
            name=MAIL_CHECK,
        )
        logger.info("Inbox check scheduled every %g minutes", settings.mail_check_minutes)
    else:
        logger.info("Gmail not configured: mail alerts are off (set GMAIL_ADDRESS and GMAIL_APP_PASSWORD)")


def last_run(value: object) -> datetime | None:
    """State values come back from MongoDB as aware datetimes; anything else means never."""
    return value if isinstance(value, datetime) else None
