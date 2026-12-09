"""Sending messages to the owner: shared by the command handlers and the scheduled tasks."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from telegram import Bot, InlineKeyboardMarkup, LinkPreviewOptions, Message
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter, TelegramError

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


def _buttons_only(job: Job) -> InlineKeyboardMarkup:
    """The job's keyboard without link buttons (Telegram refuses a message if one link looks invalid)."""
    rows = [[b for b in row if not b.url] for row in job_keyboard(job).inline_keyboard]
    return InlineKeyboardMarkup([row for row in rows if row])


async def send_job_card(bot: Bot, chat_id: int, job: Job, source_label: str) -> Message:
    text = format_job(job, datetime.now(UTC), source_label)
    try:
        return await send_message(bot, chat_id=chat_id, text=text, reply_markup=job_keyboard(job))
    except BadRequest as exc:
        if "url" not in str(exc).lower():
            raise
        logger.info("Job %s has a link Telegram refuses; sending it without link buttons", job.job_id)
        return await send_message(bot, chat_id=chat_id, text=text, reply_markup=_buttons_only(job))


async def send_jobs(bot: Bot, chat_id: int, jobs: list[Job], services: Services) -> int:
    """Send each job as its own message and mark it sent. Used by /jobs and by job alerts."""
    labels = services.source_labels
    sent = 0
    for job in jobs:
        try:
            await send_job_card(bot, chat_id, job, labels.get(job.source, job.source))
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
