"""Apply by email: 📧 on a job -> an application email with your resume attached -> ✅ Send / ✏️ Edit text /
🤖 AI rewrite / ❌ Cancel.

FR-20: an application is only ever sent from send_button, i.e. after you tap ✅ Send on that exact draft.
Safety rails: one application per job, a daily limit (APPLY_DAILY_LIMIT), the recipient must be a real
recruiter address from the post, and a double tap can't send twice.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Awaitable
from datetime import datetime

from telegram import Message, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    TypeHandler,
    filters,
)
from telegram.warnings import PTBUserWarning

from app.bot import delivery
from app.bot.auth import owner_only
from app.bot.formatters import (
    APP_CALLBACK_PREFIX,
    JOB_CALLBACK_PREFIX,
    MENU_LABELS,
    application_keyboard,
    format_application_draft,
    format_clock,
)
from app.models.application import Application as JobApplication
from app.models.application import ApplicationStatus
from app.models.job import Job, JobStatus
from app.services.ai_client import AIError
from app.services.application_writer import (
    BODY_MIN_CHARS,
    application_subject,
    build_application,
    resume_filename,
    write_application,
)
from app.services.container import Services, get_services
from app.services.recruiter_email import is_usable_recipient
from app.services.reply_drafter import DRAFT_LIMIT, find_placeholders

logger = logging.getLogger(__name__)

APPLY_COUNTER = "apply_emails"  # daily counter in the state collection
EDIT_TEXT, EDIT_AI = 1, 2
EDIT_KEY = "apply_edit_fingerprint"
EDIT_TIMEOUT_SECONDS = 600
_FP = r"[0-9a-f]{40}"
TEMPLATE_NOTE = "ℹ️ Written from a standard template because the AI is unavailable. Tap ✏️ Edit text to personalise it."
NO_RESUME = "Send me your resume as a PDF first: I attach it to every application."
MENU_TEXT = filters.Text(list(MENU_LABELS))


def _parts(update: Update) -> list[str]:
    return (update.callback_query.data or "").split(":")


def _today(services: Services) -> str:
    return datetime.now(services.settings.tz).date().isoformat()


async def _ignore_unchanged(coro: Awaitable[object]) -> None:
    try:
        await coro
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


async def _limit_problem(services: Services) -> str | None:
    limit = services.settings.apply_daily_limit
    sent = await services.state.get_daily(APPLY_COUNTER, _today(services))
    if sent >= limit:
        return f"You've sent {sent} application emails today (limit {limit}). More tomorrow."
    return None


async def _ready_problem(services: Services, job: Job) -> str | None:
    """Why this job can't be applied to by email right now, or None."""
    if services.mail_sender is None:
        return "Gmail isn't set up, so I can't send applications. Send /mail for the steps."
    if not job.apply_email or not is_usable_recipient(job.apply_email):
        return "This post has no recruiter email I can use. Tap 🚀 Apply to apply on the site."
    if await services.files.get_resume() is None:
        return NO_RESUME
    return await _limit_problem(services)


async def _show(context: ContextTypes.DEFAULT_TYPE, services: Services, chat_id: int, app: JobApplication,
                message: Message | None = None, note: str = "") -> None:
    """Show `app` as a draft with Send / Edit / Cancel, editing `message` or sending a new one."""
    resume = await services.files.get_resume()
    profile = await services.profiles.get()
    text = format_application_draft(
        app,
        attachment=resume_filename(profile, resume.filename if resume else ""),
        attachment_kb=max(1, round(resume.size / 1024)) if resume else 0,
        placeholders=find_placeholders(app.body),
        note=note,
    )
    if message is None:
        message = await delivery.send_message(context.bot, chat_id=chat_id, text=text,
                                              reply_markup=application_keyboard(app))
    else:
        await message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=application_keyboard(app),
                                link_preview_options=delivery.NO_PREVIEW)
    previous = app.draft_message_id
    await services.applications.set_draft_message(app.fingerprint, message.message_id)
    if previous and previous != message.message_id:
        try:  # the older draft's buttons would be refused anyway; remove them to avoid confusion
            await context.bot.edit_message_reply_markup(chat_id=chat_id, message_id=previous, reply_markup=None)
        except TelegramError:
            pass


async def _write_and_show(context: ContextTypes.DEFAULT_TYPE, services: Services, chat_id: int, job: Job,
                          instructions: str = "", previous: JobApplication | None = None) -> None:
    progress = await delivery.send_message(context.bot, chat_id=chat_id, text="✍️ Writing your application email…")
    profile = await services.profiles.get()
    try:
        body, ai_written = await write_application(
            services.ai, job, profile, services.settings.gmail_address,
            instructions=instructions, previous=previous.body if previous else "",
        )
    except AIError as exc:  # only a rewrite you asked for gets here; a first draft falls back to the template
        await progress.edit_text(f"⚠️ {exc.user_message}\nYour draft is unchanged. You can still tap ✏️ Edit text.")
        return
    body = body[:DRAFT_LIMIT].rstrip()
    if previous is None:
        app = await services.applications.save_draft(job, job.apply_email or "", application_subject(job, profile),
                                                     body, ai_written)
    else:
        app = await services.applications.save_edit(job.fingerprint, body, ai_written)
    if app is None:
        await progress.edit_text("You already applied to this job ✅ See 📌 Applied jobs.")
        return
    await _show(context, services, chat_id, app, progress, "" if ai_written else TEMPLATE_NOTE)


# ------------------------------------------------------------------ 📧 Apply by email


@owner_only
async def apply_email_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = get_services(context)
    fingerprint = _parts(update)[2]
    job = await services.job_search.get_job(fingerprint, await services.profiles.get())
    if job is None:
        await query.answer("I no longer have this job (jobs are kept for 60 days).")
        return
    existing = await services.applications.get(fingerprint)
    if existing and existing.applied:
        when = f" on {existing.applied_at.astimezone(services.settings.tz):%d %b}" if existing.applied_at else ""
        await query.answer(f"You already applied{when} ✅")
        return
    if existing and existing.status == ApplicationStatus.SENDING:
        await query.answer("This application is being sent right now.")
        return
    if problem := await _ready_problem(services, job):
        await query.answer(problem, show_alert=True)
        return
    if existing and existing.status == ApplicationStatus.DRAFTED:
        await query.answer("Here's your open draft")
        await _show(context, services, update.effective_chat.id, existing)
        return
    await query.answer("Writing your application…")
    await _write_and_show(context, services, update.effective_chat.id, job)


@owner_only
async def send_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Your Send tap on one exact draft version: the only way an application is ever sent (FR-20)."""
    query = update.callback_query
    services = get_services(context)
    settings = services.settings
    try:
        _, _, fingerprint, version_text = _parts(update)
        version = int(version_text)
    except ValueError:
        await query.answer()
        return
    if services.mail_sender is None:
        await query.answer("Gmail isn't set up, so I can't send.", show_alert=True)
        return
    app = await services.applications.get(fingerprint)
    if app is None:
        await query.answer("I no longer have this draft.")
        return
    if app.applied:
        await query.answer("Already sent ✅")
        return
    if app.status != ApplicationStatus.DRAFTED or app.draft_version != version:
        await query.answer("This draft was replaced or cancelled. Use the latest draft.", show_alert=True)
        return
    if placeholders := find_placeholders(app.body):
        await query.answer(f"Fill in {', '.join(placeholders)} first: tap ✏️ Edit text.", show_alert=True)
        return
    if not app.to_email or not is_usable_recipient(app.to_email):
        await query.answer("The recruiter address doesn't look right, so I won't send it.", show_alert=True)
        return
    if problem := await _limit_problem(services):
        await query.answer(problem, show_alert=True)
        return
    resume = await services.files.get_resume()
    if resume is None:
        await query.answer(NO_RESUME, show_alert=True)
        return

    claimed = await services.applications.claim_for_sending(fingerprint, version)
    if claimed is None:  # a second tap, or the draft changed in between
        await query.answer("This draft is already being sent or has changed.")
        return
    await query.answer("Sending…")
    profile = await services.profiles.get()
    message = build_application(
        to=claimed.to_email or "",
        subject=claimed.subject,
        body=claimed.body,
        from_address=settings.gmail_address,
        from_name=profile.name if profile else "",
        attachment=resume.data,
        filename=resume_filename(profile, resume.filename),
    )
    try:
        await services.mail_sender.send(message, approved_by_user=True)  # approved: this is the Send tap
    except Exception as exc:
        await services.applications.release_claim(fingerprint)
        logger.warning("Sending the application for %s failed: %s", fingerprint[:8], type(exc).__name__)
        await delivery.send_message(
            context.bot,
            chat_id=update.effective_chat.id,
            text=f"⚠️ Gmail did not accept the email ({type(exc).__name__}). Tap ✅ Send to try again.",
        )
        return

    sent = await services.applications.mark_sent(fingerprint, message["Message-ID"]) or claimed
    await services.state.increment_daily(APPLY_COUNTER, _today(services))
    await services.jobs.set_status(fingerprint, JobStatus.APPLIED)
    logger.info("Application sent for job %s", fingerprint[:8])
    text = format_application_draft(
        sent, attachment=resume_filename(profile, resume.filename), attachment_kb=max(1, round(resume.size / 1024)),
        placeholders=[],
    ).replace("Nothing is sent until you tap ✅ Send.", "")
    now = datetime.now(settings.tz)
    sent_at = (sent.applied_at or now).astimezone(settings.tz)
    await _ignore_unchanged(
        query.edit_message_text(
            f"{text.rstrip()}\n✅ <b>Sent</b> at {format_clock(sent_at, now)} with your resume. "
            "Added to 📌 Applied jobs.",
            parse_mode=ParseMode.HTML,
            reply_markup=None,
            link_preview_options=delivery.NO_PREVIEW,
        )
    )


@owner_only
async def cancel_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    app = await get_services(context).applications.discard(_parts(update)[2])
    if app is None:
        await query.answer("This draft is no longer open.")
        return
    await query.answer("Draft discarded")
    await _ignore_unchanged(
        query.edit_message_text("❌ Application discarded. Nothing was sent. "
                                "Tap 📧 Apply by email on the job to start again.")
    )


# ------------------------------------------------------------------ ✏️ Edit text / 🤖 AI rewrite (a short conversation)


async def _open_draft(update: Update, context: ContextTypes.DEFAULT_TYPE) -> JobApplication | None:
    query = update.callback_query
    app = await get_services(context).applications.get(_parts(update)[2])
    if app is None or app.status != ApplicationStatus.DRAFTED:
        await query.answer("This draft is no longer open.")
        return None
    context.chat_data[EDIT_KEY] = app.fingerprint
    await query.answer()
    return app


@owner_only
async def edit_text_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if await _open_draft(update, context) is None:
        return ConversationHandler.END
    await delivery.send_message(
        context.bot,
        chat_id=update.effective_chat.id,
        text="✏️ Send me the new email text.\nTip: copy the draft above, change what you want and send it back. "
        "Send /cancel to keep the current draft.",
    )
    return EDIT_TEXT


@owner_only
async def edit_ai_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if await _open_draft(update, context) is None:
        return ConversationHandler.END
    await delivery.send_message(
        context.bot,
        chat_id=update.effective_chat.id,
        text="🤖 What should I change? For example: <i>make it shorter</i>, or "
        "<i>mention I can join in 30 days</i>.\nSend /cancel to keep the current draft.",
    )
    return EDIT_AI


async def _draft_for_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> JobApplication | None:
    fingerprint = context.chat_data.pop(EDIT_KEY, None)
    app = await get_services(context).applications.get(fingerprint) if fingerprint else None
    if app is None or app.status != ApplicationStatus.DRAFTED:
        await update.effective_message.reply_text("That draft is no longer open.")
        return None
    return app


@owner_only
async def new_text_received(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    services = get_services(context)
    app = await _draft_for_edit(update, context)
    if app is None:
        return ConversationHandler.END
    text = (update.effective_message.text or "").strip()
    if len(text) < BODY_MIN_CHARS:
        context.chat_data[EDIT_KEY] = app.fingerprint
        await update.effective_message.reply_text("That's too short for an application. Send the full email text, "
                                                  "or /cancel to keep the draft.")
        return EDIT_TEXT
    updated = await services.applications.save_edit(app.fingerprint, text[:DRAFT_LIMIT].rstrip(), ai_written=False)
    if updated is None:
        await update.effective_message.reply_text("That draft is no longer open.")
        return ConversationHandler.END
    await _show(context, services, update.effective_chat.id, updated)
    return ConversationHandler.END


@owner_only
async def ai_instructions_received(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    services = get_services(context)
    app = await _draft_for_edit(update, context)
    if app is None:
        return ConversationHandler.END
    job = await services.job_search.get_job(app.fingerprint, await services.profiles.get())
    if job is None:
        await update.effective_message.reply_text("I no longer have this job's post, so the AI can't rewrite it. "
                                                  "Tap ✏️ Edit text instead.")
        return ConversationHandler.END
    await _write_and_show(context, services, update.effective_chat.id, job,
                          instructions=update.effective_message.text or "", previous=app)
    return ConversationHandler.END


@owner_only
async def edit_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.chat_data.pop(EDIT_KEY, None)
    await update.effective_message.reply_text("Okay, the draft stays as it is.")
    return ConversationHandler.END


async def edit_timeout(_update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.chat_data.pop(EDIT_KEY, None)


def build_edit_conversation() -> ConversationHandler:
    text = filters.TEXT & ~filters.COMMAND & ~MENU_TEXT  # menu buttons keep working mid-edit
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=PTBUserWarning, message=".*per_message.*")
        return ConversationHandler(
            entry_points=[
                CallbackQueryHandler(edit_text_button, pattern=rf"^{APP_CALLBACK_PREFIX}:t:{_FP}$"),
                CallbackQueryHandler(edit_ai_button, pattern=rf"^{APP_CALLBACK_PREFIX}:r:{_FP}$"),
            ],
            states={
                EDIT_TEXT: [MessageHandler(text, new_text_received)],
                EDIT_AI: [MessageHandler(text, ai_instructions_received)],
                ConversationHandler.TIMEOUT: [TypeHandler(Update, edit_timeout)],
            },
            fallbacks=[CommandHandler("cancel", edit_cancel)],
            conversation_timeout=EDIT_TIMEOUT_SECONDS,
            allow_reentry=True,
            name="apply_edit",
        )


def register(application: Application) -> None:
    """Register before handlers_mail, whose global /cancel would otherwise answer first."""
    application.add_handler(build_edit_conversation())
    application.add_handler(CallbackQueryHandler(apply_email_button, pattern=rf"^{JOB_CALLBACK_PREFIX}:e:{_FP}$"))
    application.add_handler(CallbackQueryHandler(send_button, pattern=rf"^{APP_CALLBACK_PREFIX}:s:{_FP}:\d+$"))
    application.add_handler(CallbackQueryHandler(cancel_button, pattern=rf"^{APP_CALLBACK_PREFIX}:c:{_FP}$"))
