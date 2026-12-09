"""In-memory stand-ins for MongoDB and the app's services, enough for the repositories' calls."""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from pymongo.errors import BulkWriteError, DuplicateKeyError

UNIQUE_FIELDS = ("fingerprint", "key")  # mirror the unique indexes on jobs.fingerprint and mails.key


def _matches(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for key, condition in query.items():
        if key == "$or":
            if not any(_matches(doc, sub) for sub in condition):
                return False
            continue
        value = doc.get(key)
        if isinstance(condition, dict) and condition and all(k.startswith("$") for k in condition):
            for op, arg in condition.items():
                if op == "$in":
                    if value not in arg:
                        return False
                elif op == "$gte":
                    if value is None or value < arg:
                        return False
                elif op == "$ne":
                    if value == arg:
                        return False
                elif op == "$nin":
                    if value in arg:
                        return False
                else:
                    raise NotImplementedError(op)
        elif value != condition:
            return False
    return True


class FakeCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, key: str, direction: int = 1) -> FakeCursor:
        self._docs.sort(key=lambda d: (d.get(key) is not None, d.get(key)), reverse=direction < 0)
        return self

    def limit(self, n: int) -> FakeCursor:
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        return self._docs[:length] if length else list(self._docs)


class FakeCollection:
    def __init__(self) -> None:
        self.docs: dict[Any, dict[str, Any]] = {}

    def _find_doc(self, query: dict[str, Any]) -> dict[str, Any] | None:
        if set(query) == {"_id"}:
            return self.docs.get(query["_id"])
        return next((d for d in self.docs.values() if _matches(d, query)), None)

    async def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        doc = self._find_doc(query)
        return copy.deepcopy(doc) if doc else None

    def find(self, query: dict[str, Any] | None = None, projection: dict[str, int] | None = None) -> FakeCursor:
        found = [copy.deepcopy(d) for d in self.docs.values() if _matches(d, query or {})]
        if projection:
            keep = {k for k, v in projection.items() if v} | {"_id"}
            found = [{k: v for k, v in d.items() if k in keep} for d in found]
        return FakeCursor(found)

    async def find_one_and_update(
        self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False, **_: Any
    ) -> dict[str, Any] | None:
        doc = self._find_doc(query)
        if doc is None:
            if not upsert:
                return None
            doc = {"_id": query["_id"], **update.get("$setOnInsert", {})}
            self.docs[doc["_id"]] = doc
        doc.update(update.get("$set", {}))
        for field, amount in update.get("$inc", {}).items():
            doc[field] = doc.get(field, 0) + amount
        return copy.deepcopy(doc)

    async def update_one(self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False) -> Any:
        doc = await self.find_one_and_update(query, update, upsert=upsert)
        return SimpleNamespace(modified_count=1 if doc else 0)

    async def insert_many(self, docs: list[dict[str, Any]], ordered: bool = True) -> Any:
        inserted, errors = [], []
        for index, doc in enumerate(docs):
            clash = doc["_id"] in self.docs or any(
                f in doc and any(d.get(f) == doc[f] for d in self.docs.values()) for f in UNIQUE_FIELDS
            )
            if clash:
                errors.append({"index": index, "code": 11000, "errmsg": "duplicate key"})
                if ordered:
                    break
                continue
            self.docs[doc["_id"]] = copy.deepcopy(doc)
            inserted.append(doc["_id"])
        if errors:
            raise BulkWriteError({"writeErrors": errors, "nInserted": len(inserted)})
        return SimpleNamespace(inserted_ids=inserted)

    async def insert_one(self, doc: dict[str, Any]) -> Any:
        clash = doc["_id"] in self.docs or any(
            f in doc and any(d.get(f) == doc[f] for d in self.docs.values()) for f in UNIQUE_FIELDS
        )
        if clash:
            raise DuplicateKeyError("duplicate key")
        self.docs[doc["_id"]] = copy.deepcopy(doc)
        return SimpleNamespace(inserted_id=doc["_id"])

    async def count_documents(self, query: dict[str, Any]) -> int:
        return sum(1 for d in self.docs.values() if _matches(d, query))


class FakeDB:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


class FakeSource:
    """A JobSource that returns given jobs, or raises the given exception."""

    def __init__(self, name: str, jobs: list | None = None, error: BaseException | None = None,
                 max_age_hours: int = 24, label: str | None = None) -> None:
        self.name = name
        self.label = label or name.title()
        self.max_age_hours = max_age_hours
        self.jobs = jobs or []
        self.error = error
        self.calls = 0

    async def search(self, roles: list[str], locations: list[str]) -> list:
        self.calls += 1
        if self.error:
            raise self.error
        return [j.model_copy() for j in self.jobs]


def make_services(db: FakeDB | None = None, sources: list | None = None, min_score: int = 40, **extra: Any):
    """Services wired to an in-memory database and fake sources. `extra` sets other fields (mail_sender, ...)."""
    from app.config import get_settings
    from app.db.repositories import (
        ApplicationRepository,
        FileRepository,
        JobRepository,
        MailRepository,
        ProfileRepository,
        StateRepository,
    )
    from app.services.container import Services
    from app.services.job_search import JobSearchService

    db = db or FakeDB()
    sources = sources if sources is not None else []
    state, jobs = StateRepository(db), JobRepository(db)
    return Services(
        settings=get_settings(),
        profiles=ProfileRepository(db),
        state=state,
        ai=AsyncMock(),
        jobs=jobs,
        job_search=JobSearchService(sources, jobs, state, min_score),
        source_labels={s.name: s.label for s in sources},
        mails=MailRepository(db),
        **{"applications": ApplicationRepository(db), "files": FileRepository(db), **extra},
    )


def make_job(**overrides: Any):
    """A fresh, well-matching Adzuna job; override any field."""
    from datetime import UTC, datetime, timedelta

    from app.models.job import Job

    fields: dict[str, Any] = {
        "source": "adzuna",
        "source_id": "1",
        "title": "Full Stack Developer",
        "company": "Acme Tech",
        "location": "Kolkata, West Bengal",
        "description": "Node.js, React, MongoDB, TypeScript and AWS. 2-4 years of experience.",
        "url": "https://www.adzuna.in/land/ad/1",
        "posted_at": datetime.now(UTC) - timedelta(hours=2),
    }
    fields.update(overrides)
    return Job(**fields)


def make_profile(**overrides: Any):
    from app.models.profile import Profile

    fields: dict[str, Any] = {
        "chat_id": 111111111,
        "name": "Test User",
        "total_experience_years": 3.3,
        "primary_roles": ["Full Stack Developer", "Node.js Developer"],
        "skills": ["Node.js", "React.js", "MongoDB", "TypeScript", "AWS"],
        "preferred_locations": ["Kolkata, India"],
        "min_exp": 2,
        "max_exp": 4,
    }
    fields.update(overrides)
    return Profile(**fields)


def raw_mail(subject: str = "Interview invitation - Full Stack Developer",
             body: str = "Hi, we would like to schedule an interview with you. Please share your available slots.",
             sender: str = "Priya Sharma <priya@acme.com>", message_id: str = "<m1@acme.com>",
             hours_ago: float = 1, headers: dict[str, str] | None = None, html: bool = False) -> bytes:
    """A real RFC 5322 message, as Gmail's IMAP would return it."""
    from datetime import UTC, datetime, timedelta
    from email.message import EmailMessage
    from email.utils import format_datetime

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "me@gmail.com"
    msg["Subject"] = subject
    msg["Message-ID"] = message_id
    msg["Date"] = format_datetime(datetime.now(UTC) - timedelta(hours=hours_ago))
    for name, value in (headers or {}).items():
        msg[name] = value
    if html:
        msg.set_content(f"<html><body><p>{body}</p></body></html>", subtype="html")
    else:
        msg.set_content(body)
    return msg.as_bytes()


def make_incoming(**overrides: Any):
    from datetime import UTC, datetime, timedelta

    from app.models.mail import IncomingMail

    fields: dict[str, Any] = {
        "uid": 101,
        "uidvalidity": 7,
        "message_id": "<m1@acme.com>",
        "from_name": "Priya Sharma",
        "from_addr": "priya@acme.com",
        "reply_to": "",
        "subject": "Interview invitation - Full Stack Developer",
        "received_at": datetime.now(UTC) - timedelta(hours=1),
        "references": "",
        "body": "Hi, we would like to schedule an interview with you. Please share your available slots.",
    }
    fields.update(overrides)
    return IncomingMail(**fields)


def make_stored_mail(**overrides: Any):
    from app.models.mail import MailCategory, MailClassification, MailStatus, StoredMail

    status = overrides.pop("status", MailStatus.ALERTED)
    incoming = make_incoming(**{k: overrides.pop(k) for k in list(overrides) if k in (
        "uid", "message_id", "from_name", "from_addr", "reply_to", "subject", "references", "body")})
    verdict = MailClassification(category=MailCategory.INTERVIEW, summary="Wants interview slots this week.",
                                 needs_reply=True, important=True)
    mail = StoredMail.from_incoming(incoming, verdict, status)
    return mail.model_copy(update=overrides)
