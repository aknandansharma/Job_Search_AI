"""Mail models (section 8.3). Only headers, IDs, the AI summary and the draft are stored: never the mail body."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

SUMMARY_LIMIT = 300


class MailCategory(StrEnum):
    SHORTLISTED = "shortlisted"
    INTERVIEW = "interview"
    ASSESSMENT = "assessment"
    REJECTION = "rejection"
    OFFER = "offer"
    OTHER = "other"


class MailStatus(StrEnum):
    ALERTED = "alerted"  # you got a Telegram alert
    SKIPPED = "skipped"  # recruiter-like, but the AI judged it not important; no alert
    PENDING = "pending"  # the AI had no credits; sorted (and alerted if important) once it works again
    IGNORED = "ignored"  # you tapped Ignore
    DRAFTED = "drafted"  # a reply draft is waiting for Send / Edit / Cancel
    SENDING = "sending"  # claimed by a Send tap; stops a double tap sending twice
    SENT = "sent"


def mail_key(message_id: str) -> str:
    """Short, fixed-length id for Telegram button data (Message-IDs can exceed the 64-byte limit)."""
    return hashlib.sha1(message_id.encode("utf-8")).hexdigest()


_CATEGORY_ALIASES = {
    "shortlist": MailCategory.SHORTLISTED,
    "interview_invite": MailCategory.INTERVIEW,
    "interview invite": MailCategory.INTERVIEW,
    "test": MailCategory.ASSESSMENT,
    "assignment": MailCategory.ASSESSMENT,
    "rejected": MailCategory.REJECTION,
}


class MailClassification(BaseModel):
    """What the AI returns for one mail (prompts/mail_classify.md)."""

    model_config = ConfigDict(extra="ignore", use_enum_values=True)

    category: MailCategory = MailCategory.OTHER
    summary: str = ""
    needs_reply: bool = False
    important: bool = False

    @field_validator("category", mode="before")
    @classmethod
    def _known_category(cls, value: Any) -> MailCategory:
        text = str(value or "").strip().lower()
        try:
            return MailCategory(text)
        except ValueError:
            return _CATEGORY_ALIASES.get(text, MailCategory.OTHER)

    @field_validator("summary", mode="before")
    @classmethod
    def _short_summary(cls, value: Any) -> str:
        text = " ".join(str(value or "").split())
        return text if len(text) <= SUMMARY_LIMIT else text[: SUMMARY_LIMIT - 1].rstrip() + "…"


@dataclass
class IncomingMail:
    """A mail read from IMAP. Lives in memory only; the body is never stored or logged."""

    uid: int
    uidvalidity: int
    message_id: str
    from_name: str
    from_addr: str
    reply_to: str
    subject: str
    received_at: datetime
    references: str
    body: str
    is_bulk: bool = False  # List-Unsubscribe / List-Id / Precedence: bulk
    is_auto_reply: bool = False

    @property
    def key(self) -> str:
        return mail_key(self.message_id)


class StoredMail(BaseModel):
    """A document in the `mails` collection. `_id` is the Message-ID (section 8.3)."""

    model_config = ConfigDict(extra="ignore", use_enum_values=True)

    message_id: str
    key: str
    uid: int
    uidvalidity: int
    thread_refs: str = ""  # References header of the original, to reply in the same thread
    from_name: str = ""
    from_addr: str
    reply_to: str = ""
    subject: str = ""
    received_at: datetime
    category: MailCategory = MailCategory.OTHER
    summary: str = ""
    needs_reply: bool = False
    important: bool = False
    status: MailStatus = MailStatus.ALERTED
    draft: str = ""
    draft_version: int = 0
    draft_message_id: int | None = None  # Telegram message showing the latest draft
    application_fp: str | None = None  # the job application this mail is about, if any
    application_label: str = ""  # "Full Stack Developer at Acme"
    created_at: datetime | None = None
    sent_at: datetime | None = None

    @classmethod
    def from_incoming(cls, mail: IncomingMail, result: MailClassification, status: MailStatus) -> StoredMail:
        return cls(
            message_id=mail.message_id,
            key=mail.key,
            uid=mail.uid,
            uidvalidity=mail.uidvalidity,
            thread_refs=mail.references,
            from_name=mail.from_name,
            from_addr=mail.from_addr,
            reply_to=mail.reply_to,
            subject=mail.subject,
            received_at=mail.received_at,
            category=result.category,
            summary=result.summary,
            needs_reply=result.needs_reply,
            important=result.important,
            status=status,
        )

    @property
    def sender(self) -> str:
        return f"{self.from_name} <{self.from_addr}>" if self.from_name else self.from_addr

    @property
    def reply_address(self) -> str:
        return self.reply_to or self.from_addr

    def to_document(self, now: datetime) -> dict[str, Any]:
        doc = self.model_dump()
        doc["_id"] = self.message_id
        doc["created_at"] = now
        return doc
