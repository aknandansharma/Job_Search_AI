"""Shared services, built once at startup and stored in application.bot_data."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from telegram.ext import ContextTypes

from app.config import Settings
from app.db.repositories import JobRepository, ProfileRepository, StateRepository
from app.services.ai_client import AIClient
from app.services.job_search import JobSearchService

if TYPE_CHECKING:
    from app.db.repositories import ApplicationRepository, FileRepository, MailRepository
    from app.services.mail_reader import MailReader
    from app.services.mail_sender import MailSender
    from app.services.mail_watcher import MailWatcher

SERVICES_KEY = "services"


@dataclass(frozen=True)
class Services:
    settings: Settings
    profiles: ProfileRepository
    state: StateRepository
    ai: AIClient
    jobs: JobRepository
    job_search: JobSearchService
    source_labels: dict[str, str] = field(default_factory=dict)  # "remoteok" -> "Remote OK"
    mails: MailRepository | None = None
    # The Gmail parts exist only when GMAIL_ADDRESS and GMAIL_APP_PASSWORD are set.
    mail_reader: MailReader | None = None
    mail_watcher: MailWatcher | None = None
    mail_sender: MailSender | None = None
    applications: ApplicationRepository | None = None
    files: FileRepository | None = None


def get_services(context: ContextTypes.DEFAULT_TYPE) -> Services:
    return context.application.bot_data[SERVICES_KEY]
