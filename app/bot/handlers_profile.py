"""/start, /help, resume upload, /profile and the /set* commands."""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from app.bot.auth import owner_only
from app.bot.formatters import HELP_TEXT, NO_PROFILE_TEXT, WELCOME_TEXT, format_profile, main_menu
from app.config import DATA_DIR
from app.models.profile import LIST_LIMITS, clean_list, parse_years
from app.services.ai_client import AIError
from app.services.container import get_services
from app.services.resume_parser import ResumeError, parse_resume, validate_upload

logger = logging.getLogger(__name__)

RESUME_PATH = DATA_DIR / "resume.pdf"  # only read once, to move an older local copy into MongoDB
SAVED_NOTE = "\n\n📎 Your resume PDF is saved: I attach it when you apply by email."


def _command_argument(update: Update) -> str:
    """Everything after the command, e.g. '/setrole A, B' -> 'A, B'."""
    message = update.effective_message
    text = (message.text or "") if message else ""
    return text.partition(" ")[2].strip()


async def _reply(update: Update, text: str) -> None:
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


@owner_only
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(WELCOME_TEXT, parse_mode=ParseMode.HTML, reply_markup=main_menu())


@owner_only
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(HELP_TEXT, parse_mode=ParseMode.HTML, reply_markup=main_menu())


@owner_only
async def show_profile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    profile = await services.profiles.get()
    if profile is None:
        await _reply(update, NO_PROFILE_TEXT)
        return
    await _reply(update, format_profile(profile, services.settings.tz))


@owner_only
async def handle_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    document = message.document
    services = get_services(context)

    try:
        validate_upload(document.file_name, document.mime_type, document.file_size)
    except ResumeError as exc:
        await message.reply_text(exc.user_message)
        return

    status = await message.reply_text("📄 Reading your resume…")
    await context.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)

    telegram_file = await document.get_file()
    pdf_bytes = bytes(await telegram_file.download_as_bytearray())
    digest = hashlib.sha256(pdf_bytes).hexdigest()
    # Keep the PDF first (in MongoDB, so the server has it too): applications attach it even if parsing fails.
    await services.files.save_resume(pdf_bytes, document.file_name or "resume.pdf", digest)

    existing = await services.profiles.get()
    if existing and existing.resume_sha256 == digest:  # FR-04: don't spend an AI call on the same file
        await status.edit_text(
            "This is the same resume I already parsed, so I kept your profile as it is. "
            "Send /profile to see it." + SAVED_NOTE
        )
        return

    try:
        parsed = await parse_resume(pdf_bytes, services.ai, today=datetime.now(services.settings.tz).date())
    except ResumeError as exc:
        logger.info("Resume not parsed: %s", type(exc).__name__)
        await status.edit_text(exc.user_message)
        return
    except AIError as exc:
        logger.info("Resume not parsed: %s", type(exc).__name__)
        await status.edit_text(exc.user_message + SAVED_NOTE + " Your profile stays as it is until the AI can read it.")
        return

    profile = await services.profiles.save_parsed(
        chat_id=update.effective_chat.id,
        parsed=parsed,
        resume_file_id=document.file_id,
        resume_sha256=digest,
    )
    await status.edit_text(
        format_profile(profile, services.settings.tz, header="✅ <b>Resume parsed</b>"),
        parse_mode=ParseMode.HTML,
    )


@owner_only
async def reject_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "Please send your resume as a PDF file (attach it as a document, not a photo)."
    )


async def _set_list(update: Update, context: ContextTypes.DEFAULT_TYPE, field: str, usage: str) -> None:
    services = get_services(context)
    values = clean_list(_command_argument(update), LIST_LIMITS[field])
    if not values:
        await _reply(update, f"Usage: <code>{usage}</code>")
        return
    chat_id = update.effective_chat.id
    setters = {
        "primary_roles": services.profiles.set_roles,
        "skills": services.profiles.set_skills,
        "preferred_locations": services.profiles.set_locations,
    }
    profile = await setters[field](chat_id, values)
    await _reply(update, format_profile(profile, services.settings.tz, header="✅ <b>Profile updated</b>"))


@owner_only
async def set_role(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_list(update, context, "primary_roles", "/setrole Full Stack Developer, Node.js Developer")


@owner_only
async def set_skills(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_list(update, context, "skills", "/setskills Node.js, React, MongoDB")


@owner_only
async def set_location(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_list(update, context, "preferred_locations", "/setlocation Kolkata, Bengaluru, Remote")


@owner_only
async def set_experience(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = get_services(context)
    argument = _command_argument(update)
    try:
        if not argument:
            raise ValueError("missing value")
        years = parse_years(argument)
    except ValueError:
        await _reply(update, "Usage: <code>/setexp 3</code> (years, between 0 and 60)")
        return
    profile = await services.profiles.set_experience(update.effective_chat.id, years)
    await _reply(update, format_profile(profile, services.settings.tz, header="✅ <b>Profile updated</b>"))


@owner_only
async def unknown(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("I didn't understand that. Send /help to see what I can do.")


def register(application: Application) -> None:
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("profile", show_profile))
    application.add_handler(CommandHandler("setrole", set_role))
    application.add_handler(CommandHandler("setexp", set_experience))
    application.add_handler(CommandHandler("setskills", set_skills))
    application.add_handler(CommandHandler("setlocation", set_location))
    application.add_handler(MessageHandler(filters.Document.ALL, handle_resume))
    application.add_handler(MessageHandler(filters.PHOTO, reject_photo))


def register_fallback(application: Application) -> None:
    """Register last, so later phases' handlers get the first chance to match."""
    application.add_handler(MessageHandler(filters.COMMAND | filters.TEXT, unknown))
