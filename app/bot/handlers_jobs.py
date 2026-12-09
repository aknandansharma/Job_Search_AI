"""/jobs, /list, /newest, /applied, /saved, /alerts, the job buttons, and the menu under the message box."""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime

from telegram import InlineKeyboardMarkup, Message, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from app.bot import handlers_profile
from app.bot.auth import owner_only
from app.bot.delivery import NO_PREVIEW, send_job_card, send_jobs, send_message
from app.bot.formatters import (
    JOB_CALLBACK_PREFIX,
    LIST_BEST,
    LIST_CALLBACK_PREFIX,
    LIST_NEWEST,
    LIST_PAGE_SIZE,
    MENU_APPLIED,
    MENU_FIND,
    MENU_HELP,
    MENU_LIST,
    MENU_NEWEST,
    MENU_PROFILE,
    MENU_SAVED,
    STATUS_CODES,
    STATUS_TOASTS,
    format_alerts_status,
    format_applied,
    format_job_list,
    format_saved,
    format_search_summary,
    job_keyboard,
    job_list_keyboard,
)
from app.models.job import JobStatus
from app.models.profile import Profile
from app.scheduler import jobs as scheduler
from app.services.container import Services, get_services
from app.services.job_search import LIST_DAYS, NEWEST_DAYS, apply_score
from app.sources.hiring_posts import looks_like_hiring_post, pasted_job

logger = logging.getLogger(__name__)

SAVED_LIMIT = 20
APPLIED_LIMIT = 30
PASTE_MIN_CHARS = 80  # shorter messages are commands or chat, not a job post
PASTE_NOTHING_TO_APPLY = (
    "I read this as a hiring post, but it has no email address or link to apply with. "
    "Copy the whole post (with the recruiter's email or the post link) and paste it again."
)
NO_ROLES_TEXT = (
    "I need your target roles first. Send your resume as a PDF, or set them with "
    "/setrole MERN Developer, Node.js Developer, React.js Developer"
)


async def _profile_with_roles(update: Update, services: Services) -> Profile | None:
    profile = await services.profiles.get()
    if profile is None or not profile.primary_roles:
        await update.effective_message.reply_text(NO_ROLES_TEXT)
        return None
    return profile


async def job_list_page(services: Services, profile: Profile, view: str, page: int
                        ) -> tuple[str, InlineKeyboardMarkup, int]:
    """(text, buttons, how many jobs in the whole list) for one page of a job list view.

    LIST_BEST: your best matches from the last week. LIST_NEWEST: every tech job in India from the
    last few days, newest first. Jobs you applied to are left out of both.
    """
    if view == LIST_NEWEST:
        jobs, days = await services.job_search.newest(profile), NEWEST_DAYS
    else:
        jobs, days = await services.job_search.recent_matches(profile), LIST_DAYS
    applied = await services.applications.applied_fingerprints([j.fingerprint for j in jobs]) if jobs else set()
    jobs = [j for j in jobs if j.fingerprint not in applied]
    pages = max(1, math.ceil(len(jobs) / LIST_PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    start = page * LIST_PAGE_SIZE
    chunk = jobs[start : start + LIST_PAGE_SIZE]
    text = format_job_list(chunk, datetime.now(UTC), days, view=view, start=start, total=len(jobs))
    return text, job_list_keyboard(chunk, view=view, page=page, pages=pages, start=start), len(jobs)


async def send_job_list(context: ContextTypes.DEFAULT_TYPE, services: Services, chat_id: int, profile: Profile,
                        only_if_any: bool = False, view: str = LIST_BEST) -> int:
    """The job list, each job openable with its Apply buttons. Returns how many jobs it holds."""
    text, keyboard, total = await job_list_page(services, profile, view, 0)
    if not total and only_if_any:
        return 0
    await send_message(context.bot, chat_id=chat_id, text=text, reply_markup=keyboard)
    return total


@owner_only
async def jobs_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    message = update.effective_message
    profile = await _profile_with_roles(update, services)
    if profile is None:
        return

    status = await message.reply_text("🔎 Searching LinkedIn, Naukri, company career pages and more… up to a minute.")
    outcome = await services.job_search.find_new_jobs(profile)
    await status.edit_text(
        format_search_summary(outcome, services.job_search.min_score),
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW,
    )
    await send_jobs(context.bot, update.effective_chat.id, outcome.jobs, services)
    if not outcome.jobs:  # nothing new: show the best recent matches, so there is always something to apply to
        await send_job_list(context, services, update.effective_chat.id, profile, only_if_any=True)


@owner_only
async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    profile = await _profile_with_roles(update, services)
    if profile is not None:
        await send_job_list(context, services, update.effective_chat.id, profile)


@owner_only
async def newest_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    profile = await _profile_with_roles(update, services)
    if profile is not None:
        await send_job_list(context, services, update.effective_chat.id, profile, view=LIST_NEWEST)


@owner_only
async def list_page_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """◀ Back, More ▶ and the view switch under a job list: redraw the same message."""
    query = update.callback_query
    services = get_services(context)
    _, view, page = (query.data or "").split(":")
    profile = await services.profiles.get()
    if profile is None:
        await query.answer()
        return
    text, keyboard, _ = await job_list_page(services, profile, view, int(page))
    await query.answer()
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                                      link_preview_options=NO_PREVIEW)
    except BadRequest as exc:  # the list hasn't changed since it was drawn
        if "not modified" not in str(exc).lower():
            raise


class _HiringPostFilter(filters.MessageFilter):
    """A pasted "we're hiring" post: long enough, and reads like one."""

    def filter(self, message: Message) -> bool:
        text = message.text or ""
        return len(text) >= PASTE_MIN_CHARS and looks_like_hiring_post(text)


HIRING_POST = _HiringPostFilter(name="hiring_post")


@owner_only
async def pasted_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """You pasted a hiring post (LinkedIn, WhatsApp, Telegram...): make it a job you can apply to."""
    services = get_services(context)
    message = update.effective_message
    job = pasted_job(message.text or "")
    if job is None:
        await message.reply_text("I couldn't find a job in this post. Paste the whole post, with the role in it.")
        return
    if not job.apply_email and not job.url:
        await message.reply_text(PASTE_NOTHING_TO_APPLY)
        return
    profile = await services.profiles.get()
    if profile is not None:
        apply_score(job, profile)
    await services.jobs.insert_new([job])
    stored = await services.jobs.get_by_fingerprint(job.fingerprint) or job  # the same job may be stored already
    if stored.status == JobStatus.NEW:
        await services.job_search.mark_sent(stored)
    await send_job_card(context.bot, update.effective_chat.id, stored.model_copy(update={"score": job.score,
                                                                                         "matched_skills": job.matched_skills}),
                        "Pasted post")


@owner_only
async def applied_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    applications = await services.applications.list_applied(APPLIED_LIMIT)
    counts = await services.applications.count_applied()
    await update.effective_message.reply_text(
        format_applied(applications, counts, services.settings.tz),
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW,
    )


@owner_only
async def saved_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    jobs = await services.jobs.list_by_status(JobStatus.SAVED, SAVED_LIMIT)
    await update.effective_message.reply_text(
        format_saved(jobs), parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW
    )


@owner_only
async def view_job_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A number tapped in the job list: send that job's card with its Apply buttons."""
    query = update.callback_query
    services = get_services(context)
    fingerprint = (query.data or "").split(":")[2]
    job = await services.job_search.get_job(fingerprint, await services.profiles.get())
    if job is None:
        await query.answer("I no longer have this job (jobs are kept for 60 days).")
        return
    await query.answer()
    await send_job_card(context.bot, update.effective_chat.id, job, services.source_labels.get(job.source, job.source))
    if job.status == JobStatus.NEW:
        await services.job_search.mark_sent(job)  # you've seen it now: no alert for it later


@owner_only
async def job_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    try:
        _, code, fingerprint = (query.data or "").split(":")
        status = STATUS_CODES[code]
    except (ValueError, KeyError):
        await query.answer()
        return

    services = get_services(context)
    job = await services.jobs.set_status(fingerprint, status)
    if job is None:
        await query.answer("I no longer have this job.")
        return
    if status == JobStatus.APPLIED:  # applied on LinkedIn / Naukri / the company site
        await services.applications.mark_applied_on_site(job)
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
    application.add_handler(CommandHandler("list", list_command))
    application.add_handler(CommandHandler("newest", newest_command))
    application.add_handler(CommandHandler("applied", applied_command))
    application.add_handler(CommandHandler("saved", saved_command))
    application.add_handler(CommandHandler("alerts", alerts_command))
    application.add_handler(
        CallbackQueryHandler(job_button, pattern=rf"^{JOB_CALLBACK_PREFIX}:[sna]:[0-9a-f]{{40}}$")
    )
    application.add_handler(
        CallbackQueryHandler(view_job_button, pattern=rf"^{JOB_CALLBACK_PREFIX}:v:[0-9a-f]{{40}}$")
    )
    application.add_handler(
        CallbackQueryHandler(list_page_button, pattern=rf"^{LIST_CALLBACK_PREFIX}:[{LIST_BEST}{LIST_NEWEST}]:\d{{1,3}}$")
    )


def register_menu(application: Application) -> None:
    """The buttons under the message box send their label as text; route each to its command."""
    routes = {
        MENU_FIND: jobs_command,
        MENU_LIST: list_command,
        MENU_NEWEST: newest_command,
        MENU_APPLIED: applied_command,
        MENU_SAVED: saved_command,
        MENU_PROFILE: handlers_profile.show_profile,
        MENU_HELP: handlers_profile.help_command,
    }
    for label, handler in routes.items():
        application.add_handler(MessageHandler(filters.Text([label]), handler))
    # After the edit conversations (registered earlier), so text typed while editing a draft stays there.
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & HIRING_POST, pasted_post))
