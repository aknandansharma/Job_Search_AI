"""Stored job document (section 8.2) and de-duplication keys (section 10.5)."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, computed_field, field_validator, model_validator

from app.services.recruiter_email import find_apply_email, is_usable_recipient

DESCRIPTION_LIMIT = 4000  # guide says ~2,000; requirements often come later in the text
CARD_SOURCE = "alerts"  # jobs read from job-alert emails: a card, not a full post
POST_SOURCE = "linkedin_posts"  # "we're hiring" posts on LinkedIn, found by web search
PASTED_SOURCE = "pasted"  # a hiring post you pasted into the chat
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


class JobStatus(StrEnum):
    NEW = "new"
    SENT = "sent"
    SAVED = "saved"
    NOT_RELEVANT = "not_relevant"
    APPLIED = "applied"


def normalise(text: str) -> str:
    """Lowercase, keep letters and digits only, single spaces."""
    return _NON_ALNUM.sub(" ", text.lower()).strip()


def city_of(location: str) -> str:
    """'Bengaluru, Karnataka' -> 'Bengaluru'."""
    return location.split(",")[0].strip()


class ApplyLink(BaseModel):
    """One place to apply, e.g. the LinkedIn post or the company's own careers page."""

    model_config = ConfigDict(extra="ignore")

    publisher: str = ""
    url: str


class Job(BaseModel):
    """One job, normalised from any source."""

    model_config = ConfigDict(extra="ignore", use_enum_values=True)

    source: str
    source_id: str
    title: str
    company: str = ""
    location: str = ""
    is_remote: bool = False
    salary_min: float | None = None
    salary_max: float | None = None
    salary_predicted: bool = False
    salary_text: str | None = None
    currency: str | None = None
    description: str = ""
    tags: list[str] = []
    url: str
    # Where the post was published (LinkedIn, Naukri.com, Indeed...) and the places to apply, best first.
    publisher: str = ""
    apply_links: list[ApplyLink] = []
    # A recruiter address written in the post ("send your CV to hr@acme.com"); enables Apply by email.
    apply_email: str | None = None
    posted_at: datetime
    score: int = 0
    matched_skills: list[str] = []
    status: JobStatus = JobStatus.NEW
    sent_at: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _find_apply_email(cls, data: Any) -> Any:
        """Look for a recruiter address in the FULL description, before it is trimmed below.

        A stored address that today's rules reject is dropped, so an old job never offers it.
        """
        if not isinstance(data, dict):
            return data
        stored = data.get("apply_email")
        if stored:
            return data if isinstance(stored, str) and is_usable_recipient(stored) else {**data, "apply_email": None}
        text = data.get("description")
        if isinstance(text, str) and "@" in text and (email := find_apply_email(text)):
            data = {**data, "apply_email": email}
        return data

    @field_validator("posted_at")
    @classmethod
    def _aware_utc(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    @field_validator("description")
    @classmethod
    def _trim_description(cls, value: str) -> str:
        return value[:DESCRIPTION_LIMIT]

    @property
    def is_card(self) -> bool:
        """Only a title, company, place and experience are known (a job-alert email card)."""
        return self.source == CARD_SOURCE

    @computed_field  # type: ignore[prop-decorator]
    @property
    def job_id(self) -> str:
        """Same job from the same source -> same id."""
        return f"{self.source}:{self.source_id}"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def fingerprint(self) -> str:
        """Same job from two sources -> same fingerprint (sha1 of title + company + city)."""
        city = "remote" if self.is_remote else normalise(city_of(self.location))
        key = "|".join((normalise(self.title), normalise(self.company), city))
        return hashlib.sha1(key.encode("utf-8")).hexdigest()

    def to_document(self, now: datetime) -> dict[str, Any]:
        doc = self.model_dump(exclude={"job_id"})
        doc["_id"] = self.job_id
        doc["created_at"] = now
        doc["status_changed_at"] = now
        return doc
