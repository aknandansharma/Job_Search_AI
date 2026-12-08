"""/jobs, /saved, /alerts and the Save / Not relevant / Applied buttons."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from app.bot.auth import owner_only
from app.bot.delivery import NO_PREVIEW, send_jobs
from app.bot.formatters import (
    JOB_CALLBACK_PREFIX,
    STATUS_CODES,
    STATUS_TOASTS,
    format_alerts_status,
    format_saved,
    format_search_summary,
    job_keyboard,
)
from app.models.job import JobStatus
from app.scheduler import jobs as scheduler
from app.services.container import get_services

logger = logging.getLogger(__name__)

SAVED_LIMIT = 20


@owner_only
async def jobs_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    message = update.effective_message
    profile = await services.profiles.get()
    if profile is None or not profile.primary_roles:
        await message.reply_text(
            "I need your target roles first. Send your resume as a PDF, or set them with "
            "/setrole Full Stack Developer, Node.js Developer"
        )
        return

    status = await message.reply_text("🔎 Searching job sources… this can take up to a minute.")
    outcome = await services.job_search.find_new_jobs(profile)
    await status.edit_text(
        format_search_summary(outcome, services.job_search.min_score),
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW,
    )
    await send_jobs(context.bot, update.effective_chat.id, outcome.jobs, services)


@owner_only
async def saved_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    jobs = await services.jobs.list_by_status(JobStatus.SAVED, SAVED_LIMIT)
    await update.effective_message.reply_text(
        format_saved(jobs), parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW
    )


@owner_only
async def job_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    try:
        _, code, fingerprint = (query.data or "").split(":")
        status = STATUS_CODES[code]
    except (ValueError, KeyError):
        await query.answer()
        return

    job = await get_services(context).jobs.set_status(fingerprint, status)
    if job is None:
        await query.answer("I no longer have this job stored.")
        return
    await query.answer(STATUS_TOASTS[status])
    try:
        await query.edit_message_reply_markup(reply_markup=job_keyboard(job))
    except BadRequest as exc:  # tapping the same button twice leaves the keyboard unchanged
        if "not modified" not in str(exc).lower():
            raise


@owner_only
async def alerts_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/alerts shows the state; /alerts on|off switches scheduled job alerts (FR-12)."""
    services = get_services(context)
    settings = services.settings
    message = update.effective_message
    argument = " ".join(context.args or []).strip().lower()
    if argument not in ("", "on", "off"):
        await message.reply_text("Use /alerts on or /alerts off. Send /alerts to see the current setting.")
        return

    profile = await services.profiles.get()
    if argument:
        profile = await services.profiles.set_alerts(update.effective_chat.id, argument == "on")
        if profile.alerts_enabled and profile.primary_roles:
            scheduler.run_alert_soon(context.job_queue)
    enabled = profile.alerts_enabled if profile else True
    await message.reply_text(
        format_alerts_status(
            enabled=enabled,
            has_roles=bool(profile and profile.primary_roles),
            interval_hours=settings.job_search_interval_hours,
            next_run=scheduler.next_alert_time(context.job_queue, settings) if enabled else None,
            quiet_start=settings.quiet_hours_start,
            quiet_end=settings.quiet_hours_end,
            switched=bool(argument),
        ),
        parse_mode=ParseMode.HTML,
    )


def register(application: Application) -> None:
    application.add_handler(CommandHandler("jobs", jobs_command))
    application.add_handler(CommandHandler("saved", saved_command))
    application.add_handler(CommandHandler("alerts", alerts_command))
    application.add_handler(
        CallbackQueryHandler(job_button, pattern=rf"^{JOB_CALLBACK_PREFIX}:[sna]:[0-9a-f]{{40}}$")
    )
