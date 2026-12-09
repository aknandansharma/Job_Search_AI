"""Job applications: an email you sent from the bot, or a job you applied to on its site and marked."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.models.job import Job


class ApplyMethod(StrEnum):
    EMAIL = "email"  # the bot emailed your resume to the recruiter address in the post
    SITE = "site"  # you applied on LinkedIn / Naukri / the company site and tapped ✅ Applied


class ApplicationStatus(StrEnum):
    DRAFTED = "drafted"  # email written, waiting for your ✅ Send tap
    SENDING = "sending"  # claimed by one Send tap; stops a double send
    SENT = "sent"
    MARKED = "marked"  # applied on the site
    CANCELLED = "cancelled"


APPLIED_STATUSES = (ApplicationStatus.SENT, ApplicationStatus.MARKED)


class Application(BaseModel):
    """The `applications` collection. One document per job (_id = the job's fingerprint)."""

    model_config = ConfigDict(extra="ignore", use_enum_values=True)

    fingerprint: str
    job_id: str
    title: str
    company: str = ""
    location: str = ""
    is_remote: bool = False
    url: str
    publisher: str = ""
    score: int = 0
    method: ApplyMethod
    status: ApplicationStatus
    to_email: str | None = None
    subject: str = ""
    body: str = ""
    ai_written: bool = False
    draft_version: int = 0
    draft_message_id: int | None = None
    message_id: str | None = None  # the sent email's Message-ID
    created_at: datetime | None = None
    updated_at: datetime | None = None
    applied_at: datetime | None = None
    # The latest email about this application (a reply, "viewed", an interview invite...)
    last_update: str = ""  # its category: interview, rejection, offer, other...
    last_update_at: datetime | None = None
    updates: int = 0

    @property
    def applied(self) -> bool:
        return self.status in APPLIED_STATUSES

    @classmethod
    def job_fields(cls, job: Job) -> dict[str, Any]:
        return {
            "fingerprint": job.fingerprint,
            "job_id": job.job_id,
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "is_remote": job.is_remote,
            "url": job.url,
            "publisher": job.publisher,
            "score": job.score,
        }

    @classmethod
    def from_document(cls, doc: dict[str, Any]) -> Application:
        return cls.model_validate({**doc, "fingerprint": doc["_id"]})
