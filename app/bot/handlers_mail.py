"""/mail, /stats, and the mail buttons: Draft reply / Ignore, then Send / Edit / Cancel (Phases 4-5).

FR-20: a reply is only ever sent from send_button, i.e. after the owner taps ✅ Send on that exact draft.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Awaitable
from datetime import UTC, datetime

from telegram import Update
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
    GMAIL_SETUP_TEXT,
    MAIL_CALLBACK_PREFIX,
    MENU_LABELS,
    draft_keyboard,
    format_clock,
    format_draft,
    format_mail_status,
    format_stats,
    mail_alert_keyboard,
)
from app.models.mail import MailStatus, StoredMail
from app.scheduler import jobs as scheduler
from app.services.ai_client import AIError
from app.services.container import Services, get_services
from app.services.job_search import LAST_RUN_KEY
from app.services.mail_sender import build_reply
from app.services.mail_watcher import LAST_CHECK_KEY
from app.services.reply_drafter import draft_reply, find_placeholders

logger = logging.getLogger(__name__)

EDITING = 1
EDIT_KEY = "edit_mail_key"
EDIT_TIMEOUT_SECONDS = 600
_KEY = r"[0-9a-f]{40}"
MENU_TEXT = filters.Text(list(MENU_LABELS))  # menu buttons keep working mid-edit


def _parts(update: Update) -> list[str]:
    return (update.callback_query.data or "").split(":")


async def _ignore_unchanged(coro: Awaitable[object]) -> None:
    """Telegram refuses an edit that changes nothing; that is fine here."""
    try:
        await coro
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


# ------------------------------------------------------------------ /mail and /stats


@owner_only
async def mail_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/mail shows the state; /mail on|off turns recruiter-mail alerts on or off."""
    services = get_services(context)
    settings = services.settings
    message = update.effective_message
    if not settings.gmail_configured or services.mail_watcher is None:
        await message.reply_text(GMAIL_SETUP_TEXT)
        return
    argument = " ".join(context.args or []).strip().lower()
    if argument not in ("", "on", "off"):
        await message.reply_text("Use /mail on or /mail off. Send /mail to see the current setting.")
        return
    profile = await services.profiles.get()
    if argument:
        profile = await services.profiles.set_mail_enabled(update.effective_chat.id, argument == "on")
        if profile.mail_enabled:
            scheduler.run_mail_check_soon(context.job_queue)
    last_check = scheduler.last_run(await services.state.get(LAST_CHECK_KEY))
    pending = (await services.mails.count_by_status()).get(MailStatus.PENDING.value, 0)
    await message.reply_text(
        format_mail_status(
            enabled=profile.mail_enabled if profile else True,
            address=settings.gmail_address,
            minutes=settings.mail_check_minutes,
            last_check=None if argument == "on" else last_check,
            tz=settings.tz,
            switched=bool(argument),
            pending=pending,
        ),
        parse_mode=ParseMode.HTML,
    )


@owner_only
async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    settings = services.settings
    today = datetime.now(settings.tz).date().isoformat()
    await update.effective_message.reply_text(
        format_stats(
            jobs=await services.jobs.count_by_status(),
            mails=await services.mails.count_by_status() if services.mails else {},
            ai_calls_today=await services.state.get_daily("ai_calls", today),
            last_job_run=scheduler.last_run(await services.state.get(LAST_RUN_KEY)),
            last_mail_check=scheduler.last_run(await services.state.get(LAST_CHECK_KEY)),
            tz=settings.tz,
            applications=await services.applications.count_applied() if services.applications else None,
        ),
        parse_mode=ParseMode.HTML,
    )


# ------------------------------------------------------------------ drafts


async def _show_new_draft(context: ContextTypes.DEFAULT_TYPE, services: Services, chat_id: int, mail: StoredMail,
                          instructions: str = "") -> None:
    """Write a draft with the AI (re-reading the mail from Gmail) and show it with Send / Edit / Cancel."""
    progress = await delivery.send_message(context.bot, chat_id=chat_id, text="✍️ Writing a reply draft…")
    body = None
    if services.mail_reader is not None:
        try:
            incoming = await services.mail_reader.fetch_one(mail.uid, mail.uidvalidity, mail.message_id)
            body = incoming.body if incoming else None
        except Exception as exc:  # the summary is enough to draft from
            logger.warning("Could not re-read mail %s from Gmail: %s", mail.key[:8], type(exc).__name__)
    profile = await services.profiles.get()
    try:
        draft = await draft_reply(services.ai, mail, body, profile, instructions=instructions, previous=mail.draft)
    except AIError as exc:
        await progress.edit_text(f"⚠️ {exc.user_message}")
        return

    previous_message = mail.draft_message_id
    updated = await services.mails.save_draft(mail.key, draft)
    if updated is None:
        await progress.edit_text("This mail was already answered, so I discarded the new draft.")
        return
    await progress.edit_text(
        format_draft(updated, find_placeholders(updated.draft)),
        parse_mode=ParseMode.HTML,
        reply_markup=draft_keyboard(updated),
        link_preview_options=delivery.NO_PREVIEW,
    )
    await services.mails.set_draft_message(mail.key, progress.message_id)
    if previous_message and previous_message != progress.message_id:
        try:  # the older draft's buttons would be refused anyway; remove them to avoid confusion
            await context.bot.edit_message_reply_markup(chat_id=chat_id, message_id=previous_message, reply_markup=None)
        except TelegramError:
            pass


@owner_only
async def draft_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = get_services(context)
    mail = await services.mails.get(_parts(update)[2])
    if mail is None:
        await query.answer("I no longer have this mail.")
        return
    if mail.status in (MailStatus.SENT, MailStatus.SENDING):
        await query.answer("You already replied to this mail ✅")
        return
    await query.answer("Writing a draft…")
    await _show_new_draft(context, services, update.effective_chat.id, mail)


@owner_only
async def ignore_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    mail = await get_services(context).mails.set_status(_parts(update)[2], MailStatus.IGNORED)
    if mail is None:
        await query.answer("Nothing to ignore: it was already answered or is gone.")
        return
    await query.answer("Ignored 🙈")
    await _ignore_unchanged(query.edit_message_reply_markup(reply_markup=mail_alert_keyboard(mail)))


@owner_only
async def send_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The owner's Send tap on one exact draft version: the only way a reply is ever sent (FR-20)."""
    query = update.callback_query
    services = get_services(context)
    settings = services.settings
    try:
        _, _, key, version_text = _parts(update)
        version = int(version_text)
    except ValueError:
        await query.answer()
        return
    if services.mail_sender is None:
        await query.answer("Gmail isn't set up, so I can't send.", show_alert=True)
        return

    mail = await services.mails.get(key)
    if mail is None:
        await query.answer("I no longer have this mail.")
        return
    if mail.status == MailStatus.SENT:
        await query.answer("Already sent ✅")
        return
    if mail.status != MailStatus.DRAFTED or mail.draft_version != version:
        await query.answer("This draft was replaced or cancelled. Use the latest draft.", show_alert=True)
        return
    if placeholders := find_placeholders(mail.draft):
        await query.answer(
            f"Fill in {', '.join(placeholders)} first: tap ✏️ Edit and tell me the details.", show_alert=True
        )
        return

    claimed = await services.mails.claim_for_sending(key, version)
    if claimed is None:  # a second tap, or the draft changed in between
        await query.answer("This draft is already being sent or has changed.")
        return
    await query.answer("Sending…")
    profile = await services.profiles.get()
    message = build_reply(claimed, claimed.draft, settings.gmail_address, profile.name if profile else "")
    try:
        await services.mail_sender.send(message, approved_by_user=True)  # approved: this is the Send tap
    except Exception as exc:
        await services.mails.release_claim(key)
        logger.warning("Sending the reply for mail %s failed: %s", key[:8], type(exc).__name__)
        await delivery.send_message(
            context.bot,
            chat_id=update.effective_chat.id,
            text=f"⚠️ Gmail did not accept the reply ({type(exc).__name__}). Tap ✅ Send to try again.",
        )
        return

    sent = await services.mails.mark_sent(key) or claimed
    sent_at = (sent.sent_at or datetime.now(UTC)).astimezone(settings.tz)
    text = format_draft(sent, []).replace("Nothing is sent until you tap ✅ Send.", "")
    await _ignore_unchanged(
        query.edit_message_text(
            f"{text.rstrip()}\n✅ <b>Sent</b> at {format_clock(sent_at, datetime.now(settings.tz))}",
            parse_mode=ParseMode.HTML,
            reply_markup=None,
            link_preview_options=delivery.NO_PREVIEW,
        )
    )


@owner_only
async def cancel_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    mail = await get_services(context).mails.discard_draft(_parts(update)[2])
    if mail is None:
        await query.answer("This draft is no longer open.")
        return
    await query.answer("Draft discarded")
    await _ignore_unchanged(
        query.edit_message_text("❌ Draft discarded. Nothing was sent. Tap ✍️ Draft reply on the alert to start again.")
    )


# ------------------------------------------------------------------ Edit (FR-18), a short conversation


@owner_only
async def edit_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    mail = await get_services(context).mails.get(_parts(update)[2])
    if mail is None or mail.status != MailStatus.DRAFTED:
        await query.answer("This draft is no longer open.")
        return ConversationHandler.END
    context.chat_data[EDIT_KEY] = mail.key
    await query.answer()
    await delivery.send_message(
        context.bot,
        chat_id=update.effective_chat.id,
        text="✏️ What should I change? For example: <i>make it shorter</i>, or "
        "<i>say I'm free Thu/Fri after 6 pm</i>.\nSend /cancel to keep the current draft.",
    )
    return EDITING


@owner_only
async def edit_instructions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    services = get_services(context)
    key = context.chat_data.pop(EDIT_KEY, None)
    mail = await services.mails.get(key) if key else None
    if mail is None or mail.status != MailStatus.DRAFTED:
        await update.effective_message.reply_text("That draft is no longer open.")
        return ConversationHandler.END
    await _show_new_draft(context, services, update.effective_chat.id, mail, instructions=update.effective_message.text)
    return ConversationHandler.END


@owner_only
async def edit_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.chat_data.pop(EDIT_KEY, None)
    await update.effective_message.reply_text("Okay, the draft stays as it is.")
    return ConversationHandler.END


async def edit_timeout(_update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.chat_data.pop(EDIT_KEY, None)


@owner_only
async def cancel_command(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("Nothing to cancel.")


def build_edit_conversation() -> ConversationHandler:
    # The conversation is tracked per chat; the CallbackQueryHandler only starts it, so PTB's
    # "per_message=False" warning does not apply here.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=PTBUserWarning, message=".*per_message.*")
        return ConversationHandler(
            entry_points=[CallbackQueryHandler(edit_button, pattern=rf"^{MAIL_CALLBACK_PREFIX}:e:{_KEY}$")],
            states={
                EDITING: [MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_TEXT, edit_instructions)],
                ConversationHandler.TIMEOUT: [TypeHandler(Update, edit_timeout)],
            },
            fallbacks=[CommandHandler("cancel", edit_cancel)],
            conversation_timeout=EDIT_TIMEOUT_SECONDS,
            allow_reentry=True,
            name="mail_edit",
        )


def register(application: Application) -> None:
    application.add_handler(CommandHandler("mail", mail_command))
    application.add_handler(CommandHandler("stats", stats_command))
    application.add_handler(build_edit_conversation())
    application.add_handler(CommandHandler("cancel", cancel_command))
    prefix = MAIL_CALLBACK_PREFIX
    application.add_handler(CallbackQueryHandler(draft_button, pattern=rf"^{prefix}:d:{_KEY}$"))
    application.add_handler(CallbackQueryHandler(ignore_button, pattern=rf"^{prefix}:i:{_KEY}$"))
    application.add_handler(CallbackQueryHandler(send_button, pattern=rf"^{prefix}:s:{_KEY}:\d+$"))
    application.add_handler(CallbackQueryHandler(cancel_button, pattern=rf"^{prefix}:c:{_KEY}$"))
