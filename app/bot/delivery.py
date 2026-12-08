"""Sending messages to the owner: shared by the command handlers and the scheduled tasks."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from telegram import Bot, LinkPreviewOptions, Message
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError

from app.bot.formatters import format_job, format_mail_alert, job_keyboard, mail_alert_keyboard
from app.models.job import Job
from app.models.mail import StoredMail
from app.services.container import Services

logger = logging.getLogger(__name__)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
SEND_GAP_SECONDS = 0.4  # stay well under Telegram's per-chat flood limit


async def send_message(bot: Bot, **kwargs: Any) -> Message:
    """bot.send_message in HTML mode without link previews, waiting once if Telegram asks us to slow down."""
    kwargs.setdefault("parse_mode", ParseMode.HTML)
    kwargs.setdefault("link_preview_options", NO_PREVIEW)
    try:
        return await bot.send_message(**kwargs)
    except RetryAfter as exc:
        delay = exc.retry_after
        await asyncio.sleep(delay.total_seconds() if isinstance(delay, timedelta) else float(delay))
        return await bot.send_message(**kwargs)


async def send_jobs(bot: Bot, chat_id: int, jobs: list[Job], services: Services) -> int:
    """Send each job as its own message and mark it sent. Used by /jobs and by job alerts."""
    labels = services.source_labels
    now = datetime.now(UTC)
    sent = 0
    for job in jobs:
        try:
            await send_message(
                bot,
                chat_id=chat_id,
                text=format_job(job, now, labels.get(job.source, job.source)),
                reply_markup=job_keyboard(job),
            )
        except TelegramError:
            logger.warning("Could not send job %s; it stays unsent", job.job_id, exc_info=True)
            continue
        await services.job_search.mark_sent(job)
        sent += 1
        await asyncio.sleep(SEND_GAP_SECONDS)
    return sent


async def send_mail_alerts(bot: Bot, chat_id: int, mails: list[StoredMail], services: Services, silent: bool) -> int:
    """One Telegram alert per important mail (FR-16). `silent` sends without a notification sound."""
    sent = 0
    for mail in mails:
        try:
            await send_message(
                bot,
                chat_id=chat_id,
                text=format_mail_alert(mail, services.settings.tz),
                reply_markup=mail_alert_keyboard(mail),
                disable_notification=silent,
            )
        except TelegramError:
            logger.warning("Could not send the alert for mail %s", mail.key[:8], exc_info=True)
            continue
        sent += 1
        await asyncio.sleep(SEND_GAP_SECONDS)
    return sent
