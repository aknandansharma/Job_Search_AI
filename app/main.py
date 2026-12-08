"""Entry point: `python -m app.main` builds the bot, registers handlers and starts long polling."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from datetime import datetime

import httpx
from pydantic import ValidationError
from telegram import BotCommand, BotCommandScopeChat, Update
from telegram.constants import ParseMode
from telegram.ext import Application, ApplicationBuilder, ContextTypes, TypeHandler

from app.bot import handlers_jobs, handlers_mail, handlers_profile
from app.bot.auth import block_strangers, is_owner
from app.bot.formatters import BOT_COMMANDS
from app.config import Settings, get_settings
from app.db import mongo
from app.health import HealthCheck, HealthServer, create_app
from app.db.repositories import JobRepository, MailRepository, ProfileRepository, StateRepository
from app.logging_setup import setup_logging
from app.scheduler import jobs as scheduler
from app.services.ai_client import AIClient
from app.services.container import SERVICES_KEY, Services
from app.services.job_search import LAST_RUN_KEY, JobSearchService
from app.services.mail_reader import MailReader
from app.services.mail_sender import MailSender
from app.services.mail_watcher import LAST_CHECK_KEY, MailWatcher
from app.sources.adzuna import AdzunaSource
from app.sources.base import HTTP_TIMEOUT, USER_AGENT, JobSource
from app.sources.company_boards import CompanyBoardsSource, parse_boards
from app.sources.jsearch import JSearchSource
from app.sources.remoteok import RemoteOKSource
from app.sources.remotive import RemotiveSource

logger = logging.getLogger(__name__)

MONGO_CLIENT_KEY = "mongo_client"
HTTP_CLIENT_KEY = "http_client"
HEALTH_SERVER_KEY = "health_server"


def build_sources(settings: Settings, http: httpx.AsyncClient, state: StateRepository) -> list[JobSource]:
    sources: list[JobSource] = []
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
    if settings.jsearch_enabled:
        sources.append(JSearchSource(http, settings.rapidapi_key.get_secret_value()))
    return sources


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
    ai = AIClient(settings, state)
    sources = build_sources(settings, http, state)
    reader = watcher = sender = None
    if settings.gmail_configured:
        password = settings.gmail_app_password.get_secret_value()
        reader = MailReader(settings.gmail_address, password)
        watcher = MailWatcher(reader, mails, state, ai, settings.gmail_address)
        sender = MailSender(settings.gmail_address, password)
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
    handlers_mail.register(application)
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
