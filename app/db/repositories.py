"""Collection access: profile, state, jobs, mails, applications and files."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pymongo import DESCENDING, ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.models.application import APPLIED_STATUSES, Application, ApplicationStatus, ApplyMethod
from app.models.job import Job, JobStatus
from app.models.mail import MailClassification, MailStatus, StoredMail
from app.models.profile import ParsedResume, Profile, experience_range

logger = logging.getLogger(__name__)

DUPLICATE_KEY = 11000

PROFILE_ID = "owner"


def _now() -> datetime:
    return datetime.now(UTC)


class ProfileRepository:
    def __init__(self, db: AsyncDatabase) -> None:
        self._col = db["profiles"]

    async def get(self) -> Profile | None:
        doc = await self._col.find_one({"_id": PROFILE_ID})
        return Profile.model_validate(doc) if doc else None

    async def save_parsed(
        self,
        chat_id: int,
        parsed: ParsedResume,
        resume_file_id: str,
        resume_sha256: str,
    ) -> Profile:
        """Store a freshly parsed resume. Keeps your locations if the resume names none."""
        existing = await self.get()
        locations = parsed.preferred_locations
        if not locations and existing:
            locations = existing.preferred_locations
        min_exp, max_exp = experience_range(parsed.total_experience_years)
        return await self._upsert(
            chat_id,
            {
                "name": parsed.name,
                "total_experience_years": parsed.total_experience_years,
                "primary_roles": parsed.primary_roles,
                "skills": parsed.skills,
                "keywords": parsed.keywords,
                "preferred_locations": locations,
                "min_exp": min_exp,
                "max_exp": max_exp,
                "resume_file_id": resume_file_id,
                "resume_sha256": resume_sha256,
            },
        )

    async def set_roles(self, chat_id: int, roles: list[str]) -> Profile:
        return await self._upsert(chat_id, {"primary_roles": roles})

    async def set_skills(self, chat_id: int, skills: list[str]) -> Profile:
        return await self._upsert(chat_id, {"skills": skills})

    async def set_locations(self, chat_id: int, locations: list[str]) -> Profile:
        return await self._upsert(chat_id, {"preferred_locations": locations})

    async def set_experience(self, chat_id: int, years: float) -> Profile:
        min_exp, max_exp = experience_range(years)
        return await self._upsert(
            chat_id, {"total_experience_years": years, "min_exp": min_exp, "max_exp": max_exp}
        )

    async def set_alerts(self, chat_id: int, enabled: bool) -> Profile:
        return await self._upsert(chat_id, {"alerts_enabled": enabled})

    async def set_mail_enabled(self, chat_id: int, enabled: bool) -> Profile:
        return await self._upsert(chat_id, {"mail_enabled": enabled})

    async def _upsert(self, chat_id: int, fields: dict[str, Any]) -> Profile:
        now = _now()
        to_set = {**fields, "chat_id": chat_id, "updated_at": now}
        defaults: dict[str, Any] = {
            "name": "",
            "total_experience_years": 0.0,
            "primary_roles": [],
            "skills": [],
            "keywords": [],
            "preferred_locations": [],
            "min_exp": None,
            "max_exp": None,
            "alerts_enabled": True,
            "mail_enabled": True,
            "created_at": now,
        }
        on_insert = {k: v for k, v in defaults.items() if k not in to_set}
        doc = await self._col.find_one_and_update(
            {"_id": PROFILE_ID},
            {"$set": to_set, "$setOnInsert": on_insert},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return Profile.model_validate(doc)


class StateRepository:
    """Small key/value store for run state (section 8.4) and daily counters."""

    def __init__(self, db: AsyncDatabase) -> None:
        self._col = db["state"]

    async def get(self, key: str, default: Any = None) -> Any:
        doc = await self._col.find_one({"_id": key})
        return doc["value"] if doc and "value" in doc else default

    async def set(self, key: str, value: Any) -> None:
        await self._col.update_one(
            {"_id": key}, {"$set": {"value": value, "updated_at": _now()}}, upsert=True
        )

    async def get_daily(self, name: str, day: str) -> int:
        doc = await self._col.find_one({"_id": f"{name}:{day}"})
        return int(doc.get("count", 0)) if doc else 0

    async def increment_daily(self, name: str, day: str) -> int:
        """Add one to today's counter for `name` and return the new total."""
        doc = await self._col.find_one_and_update(
            {"_id": f"{name}:{day}"},
            {"$inc": {"count": 1}, "$set": {"updated_at": _now()}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return int(doc["count"])


class JobRepository:
    """The `jobs` collection (section 8.2). De-duplication rules are in section 10.5."""

    def __init__(self, db: AsyncDatabase) -> None:
        self._col = db["jobs"]

    async def insert_new(self, jobs: list[Job], now: datetime | None = None) -> int:
        """Store jobs not seen before (by id or fingerprint). Returns how many were added."""
        if not jobs:
            return 0
        now = now or _now()
        existing = await self._col.find(
            {
                "$or": [
                    {"_id": {"$in": [j.job_id for j in jobs]}},
                    {"fingerprint": {"$in": [j.fingerprint for j in jobs]}},
                ]
            },
            {"_id": 1, "fingerprint": 1},
        ).to_list(None)
        seen_ids = {d["_id"] for d in existing}
        seen_fingerprints = {d.get("fingerprint") for d in existing}
        new = [j for j in jobs if j.job_id not in seen_ids and j.fingerprint not in seen_fingerprints]
        if not new:
            return 0
        try:
            result = await self._col.insert_many([j.to_document(now) for j in new], ordered=False)
            return len(result.inserted_ids)
        except BulkWriteError as exc:  # a parallel run stored some of them first
            errors = exc.details.get("writeErrors", [])
            if any(e.get("code") != DUPLICATE_KEY for e in errors):
                raise
            return int(exc.details.get("nInserted", 0))

    async def find_unsent_since(self, since: datetime, limit: int = 1000) -> list[Job]:
        docs = await self._col.find({"status": JobStatus.NEW.value, "posted_at": {"$gte": since}}).to_list(limit)
        return [Job.model_validate(d) for d in docs]

    async def mark_sent(self, job: Job, now: datetime | None = None) -> None:
        now = now or _now()
        await self._col.update_one(
            {"_id": job.job_id, "status": JobStatus.NEW.value},
            {
                "$set": {
                    "status": JobStatus.SENT.value,
                    "sent_at": now,
                    "status_changed_at": now,
                    "score": job.score,
                    "matched_skills": job.matched_skills,
                }
            },
        )

    async def set_status(self, fingerprint: str, status: JobStatus) -> Job | None:
        doc = await self._col.find_one_and_update(
            {"fingerprint": fingerprint},
            {"$set": {"status": status.value, "status_changed_at": _now()}},
            return_document=ReturnDocument.AFTER,
        )
        return Job.model_validate(doc) if doc else None

    async def list_by_status(self, status: JobStatus, limit: int = 20) -> list[Job]:
        cursor = self._col.find({"status": status.value}).sort("status_changed_at", DESCENDING).limit(limit)
        return [Job.model_validate(d) for d in await cursor.to_list(limit)]

    async def get_by_fingerprint(self, fingerprint: str) -> Job | None:
        doc = await self._col.find_one({"fingerprint": fingerprint})
        return Job.model_validate(doc) if doc else None

    async def find_recent(self, since: datetime, statuses: list[JobStatus], limit: int = 1000) -> list[Job]:
        """Jobs posted since `since` in any of `statuses` (for the job list)."""
        cursor = (
            self._col.find({"status": {"$in": [s.value for s in statuses]}, "posted_at": {"$gte": since}})
            .sort("posted_at", DESCENDING)
            .limit(limit)
        )
        return [Job.model_validate(d) for d in await cursor.to_list(limit)]

    async def count_by_status(self) -> dict[str, int]:
        return {status.value: await self._col.count_documents({"status": status.value}) for status in JobStatus}


class MailRepository:
    """The `mails` collection (section 8.3): headers, AI summary and draft only, never the body."""

    def __init__(self, db: AsyncDatabase) -> None:
        self._col = db["mails"]

    async def exists(self, message_id: str) -> bool:
        return await self._col.find_one({"_id": message_id}) is not None

    async def insert(self, mail: StoredMail, now: datetime | None = None) -> bool:
        try:
            await self._col.insert_one(mail.to_document(now or _now()))
        except DuplicateKeyError:
            return False
        return True

    async def get(self, key: str) -> StoredMail | None:
        doc = await self._col.find_one({"key": key})
        return StoredMail.model_validate(doc) if doc else None

    async def _update(self, query: dict[str, Any], update: dict[str, Any]) -> StoredMail | None:
        doc = await self._col.find_one_and_update(query, update, return_document=ReturnDocument.AFTER)
        return StoredMail.model_validate(doc) if doc else None

    async def list_by_status(self, status: MailStatus, limit: int = 10) -> list[StoredMail]:
        cursor = self._col.find({"status": status.value}).sort("received_at").limit(limit)
        return [StoredMail.model_validate(d) for d in await cursor.to_list(limit)]

    async def apply_classification(
        self, key: str, verdict: MailClassification, status: MailStatus
    ) -> StoredMail | None:
        """Store the AI's verdict for a mail that was waiting for it."""
        return await self._update(
            {"key": key, "status": MailStatus.PENDING.value},
            {"$set": {**verdict.model_dump(), "status": status.value}},
        )

    async def set_status(self, key: str, status: MailStatus) -> StoredMail | None:
        """Ignore or restore a mail; never touches one that is sent or being sent."""
        return await self._update(
            {"key": key, "status": {"$nin": [MailStatus.SENT.value, MailStatus.SENDING.value]}},
            {"$set": {"status": status.value}},
        )

    async def save_draft(self, key: str, draft: str) -> StoredMail | None:
        """Store a new draft; its version number makes Send buttons on older drafts stop working."""
        return await self._update(
            {"key": key, "status": {"$nin": [MailStatus.SENT.value, MailStatus.SENDING.value]}},
            {"$set": {"draft": draft, "status": MailStatus.DRAFTED.value}, "$inc": {"draft_version": 1}},
        )

    async def set_draft_message(self, key: str, message_id: int) -> None:
        await self._col.update_one({"key": key}, {"$set": {"draft_message_id": message_id}})

    async def discard_draft(self, key: str) -> StoredMail | None:
        return await self._update(
            {"key": key, "status": MailStatus.DRAFTED.value},
            {"$set": {"draft": "", "status": MailStatus.ALERTED.value}, "$inc": {"draft_version": 1}},
        )

    async def claim_for_sending(self, key: str, version: int) -> StoredMail | None:
        """Atomically move exactly this draft version from drafted to sending. None means: don't send."""
        return await self._update(
            {"key": key, "status": MailStatus.DRAFTED.value, "draft_version": version},
            {"$set": {"status": MailStatus.SENDING.value}},
        )

    async def release_claim(self, key: str) -> None:
        """Sending failed: make the draft sendable again."""
        await self._col.update_one(
            {"key": key, "status": MailStatus.SENDING.value}, {"$set": {"status": MailStatus.DRAFTED.value}}
        )

    async def mark_sent(self, key: str, now: datetime | None = None) -> StoredMail | None:
        return await self._update(
            {"key": key, "status": MailStatus.SENDING.value},
            {"$set": {"status": MailStatus.SENT.value, "sent_at": now or _now()}},
        )

    async def count_by_status(self) -> dict[str, int]:
        return {status.value: await self._col.count_documents({"status": status.value}) for status in MailStatus}


class ApplicationRepository:
    """The `applications` collection: one document per job, keyed by the job's fingerprint.

    An email application goes DRAFTED -> SENDING (claimed by one Send tap) -> SENT. A job you applied
    to on its site is MARKED. SENT and MARKED are final: a draft never overwrites them.
    """

    def __init__(self, db: AsyncDatabase) -> None:
        self._col = db["applications"]

    async def get(self, fingerprint: str) -> Application | None:
        doc = await self._col.find_one({"_id": fingerprint})
        return Application.from_document(doc) if doc else None

    async def save_draft(self, job: Job, to_email: str, subject: str, body: str, ai_written: bool) -> Application | None:
        """Store a new email draft (version + 1). None if you already applied to this job."""
        now = _now()
        fields = {
            **Application.job_fields(job),
            "method": ApplyMethod.EMAIL.value,
            "status": ApplicationStatus.DRAFTED.value,
            "to_email": to_email,
            "subject": subject,
            "body": body,
            "ai_written": ai_written,
            "updated_at": now,
        }
        fields.pop("fingerprint")
        existing = await self.get(job.fingerprint)
        if existing is None:
            try:
                await self._col.insert_one({"_id": job.fingerprint, **fields, "draft_version": 1, "created_at": now})
            except DuplicateKeyError:  # a parallel tap stored one first
                return None
            return await self.get(job.fingerprint)
        if existing.status in (*APPLIED_STATUSES, ApplicationStatus.SENDING):
            return None
        doc = await self._col.find_one_and_update(
            {"_id": job.fingerprint, "status": {"$in": [ApplicationStatus.DRAFTED.value, ApplicationStatus.CANCELLED.value]}},
            {"$set": fields, "$inc": {"draft_version": 1}},
            return_document=ReturnDocument.AFTER,
        )
        return Application.from_document(doc) if doc else None

    async def save_edit(self, fingerprint: str, body: str, ai_written: bool) -> Application | None:
        """Replace an open draft's text (version + 1)."""
        doc = await self._col.find_one_and_update(
            {"_id": fingerprint, "status": ApplicationStatus.DRAFTED.value},
            {"$set": {"body": body, "ai_written": ai_written, "updated_at": _now()}, "$inc": {"draft_version": 1}},
            return_document=ReturnDocument.AFTER,
        )
        return Application.from_document(doc) if doc else None

    async def set_draft_message(self, fingerprint: str, message_id: int) -> None:
        await self._col.update_one({"_id": fingerprint}, {"$set": {"draft_message_id": message_id}})

    async def claim_for_sending(self, fingerprint: str, version: int) -> Application | None:
        """Atomically move this exact draft version to SENDING, so a double tap sends once."""
        doc = await self._col.find_one_and_update(
            {"_id": fingerprint, "status": ApplicationStatus.DRAFTED.value, "draft_version": version},
            {"$set": {"status": ApplicationStatus.SENDING.value, "updated_at": _now()}},
            return_document=ReturnDocument.AFTER,
        )
        return Application.from_document(doc) if doc else None

    async def release_claim(self, fingerprint: str) -> None:
        await self._col.update_one(
            {"_id": fingerprint, "status": ApplicationStatus.SENDING.value},
            {"$set": {"status": ApplicationStatus.DRAFTED.value, "updated_at": _now()}},
        )

    async def mark_sent(self, fingerprint: str, message_id: str) -> Application | None:
        now = _now()
        doc = await self._col.find_one_and_update(
            {"_id": fingerprint, "status": ApplicationStatus.SENDING.value},
            {"$set": {"status": ApplicationStatus.SENT.value, "message_id": message_id, "applied_at": now,
                      "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return Application.from_document(doc) if doc else None

    async def discard(self, fingerprint: str) -> Application | None:
        doc = await self._col.find_one_and_update(
            {"_id": fingerprint, "status": ApplicationStatus.DRAFTED.value},
            {"$set": {"status": ApplicationStatus.CANCELLED.value, "updated_at": _now()}},
            return_document=ReturnDocument.AFTER,
        )
        return Application.from_document(doc) if doc else None

    async def mark_applied_on_site(self, job: Job) -> Application:
        """Record that you applied on the job's site. An email you already sent stays as it is."""
        existing = await self.get(job.fingerprint)
        if existing and existing.applied:
            return existing
        now = _now()
        fields = {**Application.job_fields(job), "method": ApplyMethod.SITE.value,
                  "status": ApplicationStatus.MARKED.value, "applied_at": now, "updated_at": now}
        fields.pop("fingerprint")
        doc = await self._col.find_one_and_update(
            {"_id": job.fingerprint},
            {"$set": fields, "$setOnInsert": {"created_at": now, "draft_version": 0}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return Application.from_document(doc)

    async def applied_fingerprints(self, fingerprints: list[str]) -> set[str]:
        """Which of these jobs you already applied to."""
        docs = await self._col.find(
            {"_id": {"$in": fingerprints}, "status": {"$in": [s.value for s in APPLIED_STATUSES]}}, {"_id": 1}
        ).to_list(None)
        return {d["_id"] for d in docs}

    async def list_applied(self, limit: int = 30) -> list[Application]:
        cursor = (
            self._col.find({"status": {"$in": [s.value for s in APPLIED_STATUSES]}})
            .sort("applied_at", DESCENDING)
            .limit(limit)
        )
        return [Application.from_document(d) for d in await cursor.to_list(limit)]

    async def list_active(self, since: datetime, limit: int = 300) -> list[Application]:
        """Applications made since `since`, newest first: the ones a new email may be about."""
        cursor = (
            self._col.find({"status": {"$in": [s.value for s in APPLIED_STATUSES]}, "applied_at": {"$gte": since}})
            .sort("applied_at", DESCENDING)
            .limit(limit)
        )
        return [Application.from_document(d) for d in await cursor.to_list(limit)]

    async def record_update(self, fingerprint: str, category: str, at: datetime) -> None:
        await self._col.update_one(
            {"_id": fingerprint},
            {"$set": {"last_update": category, "last_update_at": at, "updated_at": _now()}, "$inc": {"updates": 1}},
        )

    async def count_applied(self) -> dict[str, int]:
        """{'email': n, 'site': n} for applications you made."""
        counts: dict[str, int] = {}
        for method in ApplyMethod:
            counts[method.value] = await self._col.count_documents(
                {"method": method.value, "status": {"$in": [s.value for s in APPLIED_STATUSES]}}
            )
        return counts


@dataclass(frozen=True)
class StoredFile:
    data: bytes
    filename: str
    sha256: str
    uploaded_at: datetime | None

    @property
    def size(self) -> int:
        return len(self.data)


class FileRepository:
    """Small files kept in MongoDB, so every copy of the bot (Mac or server) has them: your resume PDF."""

    RESUME_ID = "resume"

    def __init__(self, db: AsyncDatabase) -> None:
        self._col = db["files"]

    async def save_resume(self, data: bytes, filename: str, sha256: str) -> None:
        await self._col.update_one(
            {"_id": self.RESUME_ID},
            {"$set": {"data": data, "filename": filename, "sha256": sha256, "content_type": "application/pdf",
                      "size": len(data), "uploaded_at": _now()}},
            upsert=True,
        )

    async def get_resume(self) -> StoredFile | None:
        doc = await self._col.find_one({"_id": self.RESUME_ID})
        if not doc or not doc.get("data"):
            return None
        return StoredFile(bytes(doc["data"]), doc.get("filename") or "resume.pdf", doc.get("sha256") or "",
                          doc.get("uploaded_at"))
