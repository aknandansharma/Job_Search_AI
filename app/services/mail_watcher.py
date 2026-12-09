"""The mail flow (section 4): new inbox mail -> keyword filter -> AI -> stored summary -> alert list.

Mail about one of your job applications (a reply to the email the bot sent, the company writing,
"your application was viewed") is always alerted and recorded on the application.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from app.db.repositories import ApplicationRepository, MailRepository, StateRepository
from app.models.application import Application
from app.models.mail import IncomingMail, MailClassification, MailStatus, StoredMail
from app.models.profile import Profile
from app.services.ai_client import AIClient, AIError, AIQuotaError
from app.services.application_tracker import application_label, find_application
from app.services.mail_classifier import (
    SENT_BY_YOU,
    classify,
    clearly_recruiter,
    fallback_classification,
    skip_reason,
)
from app.services.mail_reader import MailReader

logger = logging.getLogger(__name__)

LAST_UID_KEY = "imap_last_uid"
UIDVALIDITY_KEY = "imap_uidvalidity"
LAST_CHECK_KEY = "last_mail_check"
PENDING_PER_CHECK = 10  # mails held while the AI had no credits, re-read from Gmail and sorted per check
NO_CREDITS = "the AI account is out of credits"
APPLICATION_WINDOW = timedelta(days=90)  # older applications are not linked to new mail


class MailWatcher:
    def __init__(self, reader: MailReader, mails: MailRepository, state: StateRepository, ai: AIClient,
                 own_address: str, applications: ApplicationRepository | None = None) -> None:
        self._reader = reader
        self._applications = applications
        self._mails = mails
        self._state = state
        self._ai = ai
        self._own_address = own_address
        self._lock = asyncio.Lock()  # a scheduled check and "/mail on" must not overlap
        self._ai_out_of_credits = False

    async def _classify(self, mail: IncomingMail, profile: Profile | None) -> MailClassification | None:
        """The AI's verdict; a fallback alert if the AI fails; None if it has no credits (hold the mail)."""
        if self._ai_out_of_credits:
            return None
        try:
            return await classify(mail, profile, self._ai)
        except AIQuotaError:
            self._ai_out_of_credits = True  # for the rest of this check; no point asking again
            return None
        except AIError as exc:
            logger.warning("AI could not classify mail UID %s (%s); alerting anyway", mail.uid, type(exc).__name__)
            return fallback_classification()

    async def _sort_held_mail(self, profile: Profile | None) -> list[StoredMail]:
        """Mails held while the AI had no credits: read them again from Gmail and sort them now."""
        alerts: list[StoredMail] = []
        for held in await self._mails.list_by_status(MailStatus.PENDING, PENDING_PER_CHECK):
            incoming = await self._reader.fetch_one(held.uid, held.uidvalidity, held.message_id)
            if incoming is None:  # deleted from the inbox meanwhile
                await self._mails.apply_classification(held.key, MailClassification(), MailStatus.SKIPPED)
                continue
            verdict = await self._classify(incoming, profile)
            if verdict is None:
                break
            status = MailStatus.ALERTED if verdict.important else MailStatus.SKIPPED
            updated = await self._mails.apply_classification(held.key, verdict, status)
            if updated is not None and verdict.important:
                alerts.append(updated)
        return alerts

    async def _active_applications(self) -> list[Application]:
        if self._applications is None:
            return []
        return await self._applications.list_active(datetime.now(UTC) - APPLICATION_WINDOW)

    async def check(self, profile: Profile | None) -> list[StoredMail]:
        """Process new mail once. Returns the mails you should be alerted about, oldest first."""
        async with self._lock:
            self._ai_out_of_credits = False
            alerts = await self._sort_held_mail(profile)

            last_uid = await self._state.get(LAST_UID_KEY)
            validity = await self._state.get(UIDVALIDITY_KEY)
            result = await self._reader.fetch_new(last_uid, validity)
            skipped: dict[str, int] = {}
            held = linked = 0
            applications = await self._active_applications() if result.mails else []
            for mail in result.mails:
                if await self._mails.exists(mail.message_id):
                    continue
                reason = skip_reason(mail, self._own_address)
                application = None
                if applications and reason != SENT_BY_YOU:
                    application = find_application(applications, from_addr=mail.from_addr, from_name=mail.from_name,
                                                   subject=mail.subject, references=mail.references)
                if reason and application is None:
                    skipped[reason] = skipped.get(reason, 0) + 1
                    continue
                verdict = await self._classify(mail, profile)
                if application is not None:
                    # Always worth knowing, even a "we received your application".
                    verdict = (verdict or fallback_classification(NO_CREDITS)).model_copy(update={"important": True})
                if verdict is None and clearly_recruiter(mail):
                    verdict = fallback_classification(NO_CREDITS)  # don't make you wait for an interview invite
                if verdict is None:
                    await self._mails.insert(StoredMail.from_incoming(mail, MailClassification(), MailStatus.PENDING))
                    held += 1
                    continue
                status = MailStatus.ALERTED if verdict.important else MailStatus.SKIPPED
                stored = StoredMail.from_incoming(mail, verdict, status)
                if application is not None:
                    stored = stored.model_copy(update={"application_fp": application.fingerprint,
                                                       "application_label": application_label(application)})
                if await self._mails.insert(stored) and verdict.important:
                    alerts.append(stored)
                    if application is not None and self._applications is not None:
                        await self._applications.record_update(application.fingerprint, stored.category,
                                                               mail.received_at)
                        linked += 1

            await self._state.set(UIDVALIDITY_KEY, result.uidvalidity)
            await self._state.set(LAST_UID_KEY, result.last_uid)
            await self._state.set(LAST_CHECK_KEY, datetime.now(UTC))
            # Only counts and UIDs are logged: never senders, subjects or bodies.
            logger.info(
                "Mail check: %d new, %d alert(s) (%d about your applications), %d waiting for AI credits, skipped %s",
                len(result.mails),
                len(alerts),
                linked,
                held,
                ", ".join(f"{n} {why}" for why, n in skipped.items()) or "none",
            )
            return alerts
