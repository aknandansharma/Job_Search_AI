"""Entry point: `python -m app.main` builds the bot, registers handlers and starts long polling."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
import time
from datetime import datetime

import httpx
from pydantic import ValidationError
from telegram import BotCommand, BotCommandScopeChat, Update
from telegram.constants import ParseMode
from telegram.ext import Application, ApplicationBuilder, ContextTypes, TypeHandler

from app.bot import handlers_apply, handlers_jobs, handlers_mail, handlers_profile
from app.bot.auth import block_strangers, is_owner
from app.bot.formatters import BOT_COMMANDS, MENU_VERSION, WHATS_NEW_TEXT, main_menu
from app.config import Settings, get_settings
from app.db import mongo
from app.health import HealthCheck, HealthServer, create_app
from app.db.repositories import (
    ApplicationRepository,
    FileRepository,
    JobRepository,
    MailRepository,
    ProfileRepository,
    StateRepository,
)
from app.logging_setup import setup_logging
from app.scheduler import jobs as scheduler
from app.services.ai_client import AIClient
from app.services.container import SERVICES_KEY, Services
from app.services.job_search import LAST_RUN_KEY, JobSearchService
from app.services.mail_reader import MailReader
from app.services.mail_sender import MailSender
from app.services.mail_watcher import LAST_CHECK_KEY, MailWatcher
from app.sources.adzuna import AdzunaSource
from app.sources.alert_mails import AlertMailSource
from app.sources.base import HTTP_TIMEOUT, USER_AGENT, JobSource
from app.sources.company_boards import CompanyBoardsSource, parse_boards
from app.sources.hiring_posts import LinkedInPostsSource
from app.sources.jsearch import JSearchSource
from app.sources.remoteok import RemoteOKSource
from app.sources.remotive import RemotiveSource

logger = logging.getLogger(__name__)

MONGO_CLIENT_KEY = "mongo_client"
HTTP_CLIENT_KEY = "http_client"
HEALTH_SERVER_KEY = "health_server"
MENU_VERSION_KEY = "menu_version"


def build_sources(settings: Settings, http: httpx.AsyncClient, state: StateRepository,
                  reader: MailReader | None = None) -> list[JobSource]:
    sources: list[JobSource] = []
    if reader is not None and settings.job_alert_mails:  # LinkedIn, Naukri, Hirist... alert emails in your Gmail
        sources.append(AlertMailSource(reader, state))
    boards = parse_boards(settings.company_boards)
    if boards:
        sources.append(CompanyBoardsSource(http, boards, settings.company_boards_max_age_days))
    if settings.adzuna_app_id and settings.adzuna_app_key.get_secret_value():  # paid plan; off without keys
        sources.append(
            AdzunaSource(
                http,
                settings.adzuna_app_id,
                settings.adzuna_app_key.get_secret_value(),
                settings.adzuna_country,
            )
        )
    sources += [RemotiveSource(http, state), RemoteOKSource(http, state)]
    if settings.jsearch_enabled:  # LinkedIn, Naukri, Indeed... via Google for Jobs; skipped until RAPIDAPI_KEY is set
        sources.append(
            JSearchSource(
                http,
                settings.rapidapi_key.get_secret_value(),
                state,
                monthly_limit=settings.jsearch_monthly_limit,
                daily_limit=settings.jsearch_daily_limit,
                queries_per_run=settings.jsearch_queries_per_run,
                date_posted=settings.jsearch_date_posted,
                tz=settings.tz,
            )
        )
    if settings.linkedin_posts_enabled:  # "we're hiring" posts via Tavily; skipped until TAVILY_API_KEY is set
        sources.append(
            LinkedInPostsSource(
                http,
                settings.tavily_api_key.get_secret_value(),
                state,
                monthly_limit=settings.linkedin_posts_monthly_limit,
                daily_limit=settings.linkedin_posts_daily_limit,
                tz=settings.tz,
            )
        )
    return sources


async def move_local_resume(files: FileRepository) -> None:
    """Older versions kept the resume only in data/resume.pdf; keep it in MongoDB so every copy has it."""
    path = handlers_profile.RESUME_PATH
    if path.is_file() and await files.get_resume() is None:
        data = path.read_bytes()
        await files.save_resume(data, path.name, hashlib.sha256(data).hexdigest())
        logger.info("Moved the resume from %s into MongoDB", path.name)


async def show_whats_new(application: Application, settings: Settings, state: StateRepository) -> None:
    """Once per menu version: tell the owner what changed and show the menu buttons."""
    if (await state.get(MENU_VERSION_KEY, 0) or 0) >= MENU_VERSION:
        return
    await application.bot.send_message(
        settings.allowed_chat_id, WHATS_NEW_TEXT, parse_mode=ParseMode.HTML, reply_markup=main_menu()
    )
    await state.set(MENU_VERSION_KEY, MENU_VERSION)


def make_health_check(application: Application) -> HealthCheck:
    started = time.monotonic()

    def iso(value: object) -> str | None:
        return value.isoformat() if isinstance(value, datetime) else None

    async def check() -> dict[str, object]:
        client = application.bot_data.get(MONGO_CLIENT_KEY)
        services: Services | None = application.bot_data.get(SERVICES_KEY)
        mongo_ok = False
        if client is not None:
            try:
                await asyncio.wait_for(client.admin.command("ping"), timeout=3)
                mongo_ok = True
            except Exception:
                logger.warning("Health check: MongoDB ping failed")
        polling = bool(application.updater and application.updater.running)
        body: dict[str, object] = {
            "status": "ok" if mongo_ok and polling else "degraded",
            "telegram": "polling" if polling else "stopped",
            "mongo": "ok" if mongo_ok else "unreachable",
            "uptime_seconds": int(time.monotonic() - started),
        }
        if services is not None and mongo_ok:
            body["gmail"] = "on" if services.mail_watcher else "off"
            body["last_job_search"] = iso(await services.state.get(LAST_RUN_KEY))
            body["last_mail_check"] = iso(await services.state.get(LAST_CHECK_KEY))
        return body

    return check


async def on_startup(application: Application) -> None:
    settings = get_settings()
    client, db = await mongo.connect(settings)
    http = httpx.AsyncClient(timeout=HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
    state = StateRepository(db)
    jobs = JobRepository(db)
    mails = MailRepository(db)
    files = FileRepository(db)
    ai = AIClient(settings, state)
    applications = ApplicationRepository(db)
    reader = watcher = sender = None
    if settings.gmail_configured:
        password = settings.gmail_app_password.get_secret_value()
        reader = MailReader(settings.gmail_address, password)
        watcher = MailWatcher(reader, mails, state, ai, settings.gmail_address, applications)
        sender = MailSender(settings.gmail_address, password)
    sources = build_sources(settings, http, state, reader)
    application.bot_data[MONGO_CLIENT_KEY] = client
    application.bot_data[HTTP_CLIENT_KEY] = http
    application.bot_data[SERVICES_KEY] = Services(
        settings=settings,
        profiles=ProfileRepository(db),
        state=state,
        ai=ai,
        jobs=jobs,
        job_search=JobSearchService(sources, jobs, state, settings.min_score),
        source_labels={s.name: s.label for s in sources},
        mails=mails,
        mail_reader=reader,
        mail_watcher=watcher,
        mail_sender=sender,
        applications=applications,
        files=files,
    )
    try:
        await application.bot.set_my_commands(
            [BotCommand(name, description) for name, description in BOT_COMMANDS],
            scope=BotCommandScopeChat(chat_id=settings.allowed_chat_id),
        )
    except Exception:
        logger.warning("Could not set the bot command menu", exc_info=True)
    scheduler.schedule(application, settings)

    async def warn_owner(text: str) -> None:
        await application.bot.send_message(settings.allowed_chat_id, text)

    ai.set_limit_alert(warn_owner)
    try:
        await move_local_resume(files)
        await show_whats_new(application, settings, state)
    except Exception:
        logger.warning("Startup extras failed", exc_info=True)
    if settings.health_port:
        health = HealthServer(create_app(make_health_check(application)), settings.health_host, settings.health_port)
        health.start()
        application.bot_data[HEALTH_SERVER_KEY] = health
        logger.info("Health check on http://%s:%s/health", settings.health_host, settings.health_port)
    logger.info(
        "Bot started; answering chat %s only; job sources: %s",
        settings.allowed_chat_id,
        ", ".join(s.label for s in sources),
    )


async def on_shutdown(application: Application) -> None:
    health = application.bot_data.pop(HEALTH_SERVER_KEY, None)
    if health is not None:
        await health.stop()
    http = application.bot_data.pop(HTTP_CLIENT_KEY, None)
    if http is not None:
        await http.aclose()
    client = application.bot_data.pop(MONGO_CLIENT_KEY, None)
    if client is not None:
        await client.close()
    logger.info("Bot stopped")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Unhandled error while handling an update", exc_info=context.error)
    if is_owner(update) and isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ Something went wrong on my side. Please try again.", parse_mode=ParseMode.HTML
            )
        except Exception:
            logger.warning("Could not send the error message", exc_info=True)


def build_application(settings: Settings) -> Application:
    application = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token.get_secret_value())
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )
    # Group -1 runs first: anything not from the owner stops here (FR-01).
    application.add_handler(TypeHandler(Update, block_strangers), group=-1)
    handlers_profile.register(application)
    handlers_jobs.register(application)
    handlers_apply.register(application)  # before handlers_mail: its global /cancel must not answer first
    handlers_mail.register(application)
    handlers_jobs.register_menu(application)
    handlers_profile.register_fallback(application)
    application.add_error_handler(on_error)
    return application


def main() -> None:
    try:
        settings = get_settings()
    except ValidationError as exc:
        missing = ", ".join(str(err["loc"][0]).upper() for err in exc.errors())
        print(
            f"Configuration error in .env: {missing}\n"
            "Copy .env.example to .env and fill in the values (see README.md).\n\n"
            f"{exc}",
            file=sys.stderr,
        )
        sys.exit(1)

    setup_logging(settings)
    application = build_application(settings)
    # Retry the first contact with Telegram so a network blip at startup does not stop the bot.
    application.run_polling(allowed_updates=Update.ALL_TYPES, bootstrap_retries=5)


if __name__ == "__main__":
    main()
