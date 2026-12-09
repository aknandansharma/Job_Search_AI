"""Gmail SMTP sender (section 10.7). It refuses to send unless the owner approved (FR-20)."""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from app.models.mail import StoredMail

logger = logging.getLogger(__name__)

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


class SendNotApprovedError(PermissionError):
    """Raised when send() is called without the owner's explicit Send tap."""


def reply_subject(subject: str) -> str:
    subject = subject.strip()
    return subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()


def build_reply(mail: StoredMail, body: str, from_address: str, from_name: str = "") -> EmailMessage:
    """A proper reply: In-Reply-To and References keep it in the same Gmail thread (FR-19)."""
    message = EmailMessage()
    message["From"] = formataddr((from_name, from_address)) if from_name else from_address
    message["To"] = mail.reply_address
    message["Subject"] = reply_subject(mail.subject)
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=from_address.rpartition("@")[2] or None)
    message["In-Reply-To"] = mail.message_id
    message["References"] = " ".join(part for part in (mail.thread_refs, mail.message_id) if part)
    message.set_content(body)
    return message


class MailSender:
    def __init__(self, address: str, app_password: str, host: str = SMTP_HOST, port: int = SMTP_PORT,
                 timeout: float = 30) -> None:
        self._address = address
        self._password = app_password
        self._host = host
        self._port = port
        self._timeout = timeout

    async def send(self, message: EmailMessage, *, approved_by_user: bool) -> None:
        # FR-20: the only caller passes True from the owner's Send tap. Anything else is refused.
        if approved_by_user is not True:
            raise SendNotApprovedError("Refusing to send: the owner has not approved this mail")
        await asyncio.to_thread(self._send, message)
        # Never log the content; and get_content() fails on mails with attachments, so don't touch it here.
        kind = "Reply" if message["In-Reply-To"] else "Mail"
        attachments = sum(1 for _ in message.iter_attachments()) if message.is_multipart() else 0
        logger.info("%s sent (%d attachment%s)", kind, attachments, "" if attachments == 1 else "s")

    def _send(self, message: EmailMessage) -> None:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(self._host, self._port, timeout=self._timeout, context=context) as smtp:
            smtp.login(self._address, self._password)
            smtp.send_message(message)
