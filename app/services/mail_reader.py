"""Gmail IMAP reader with UID-based incremental fetch (section 10.6).

The inbox is opened read-only and bodies are fetched with BODY.PEEK, so mails stay unread.
imaplib is blocking, so every call runs in a worker thread.
"""

from __future__ import annotations

import asyncio
import email
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime

from app.models.mail import IncomingMail
from app.sources.base import html_to_text

logger = logging.getLogger(__name__)

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
FETCH_BYTES = 262_144  # the first 256 KB holds the text; big attachments are not downloaded
BODY_LIMIT = 6000
MAX_PER_CHECK = 25
FIRST_RUN_HOURS = 24
ALERT_FETCH_BYTES = 1_048_576  # job-alert emails are big HTML; 1 MB holds every card
MAX_ALERT_MAILS = 20  # per check
ALERT_FIRST_RUN_DAYS = 3
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_QUOTE_START = re.compile(r"^(On .{4,300}wrote:|-{2,}\s*Original Message\s*-{2,}|_{10,})\s*$", re.IGNORECASE)
_AUTO_REPLY_SUBJECT = re.compile(r"^(automatic reply|auto:|auto-reply|out of (the )?office)", re.IGNORECASE)


class MailAuthError(Exception):
    """Gmail refused the address / app password."""


@dataclass
class FetchResult:
    mails: list[IncomingMail]
    uidvalidity: int
    last_uid: int  # highest UID looked at; the next check starts after it


@dataclass
class AlertMail:
    """A job-alert email (LinkedIn, Naukri...). In memory only: the jobs are kept, never the mail."""

    uid: int
    sender: str
    received_at: datetime
    html: str


@dataclass
class AlertFetchResult:
    mails: list[AlertMail]
    uidvalidity: int
    last_uid: int


# ------------------------------------------------------------------ parsing (pure functions)


def imap_date(moment: datetime) -> str:
    """IMAP wants '08-Dec-2026' with English month names whatever the locale."""
    return f"{moment.day:02d}-{_MONTHS[moment.month - 1]}-{moment.year}"


def _header(msg: Message, name: str) -> str:
    try:
        value = msg.get(name)
    except Exception:  # a malformed header must not lose the whole mail
        return ""
    return " ".join(str(value).split()) if value is not None else ""


def strip_quoted(text: str) -> str:
    """Drop the quoted earlier conversation, which only costs AI tokens."""
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if _QUOTE_START.match(stripped):
            break
        if not stripped.startswith(">"):
            lines.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def extract_body(msg: Message) -> str:
    try:
        part = msg.get_body(preferencelist=("plain", "html"))  # type: ignore[attr-defined]
    except Exception:
        part = None
    if part is None:
        return ""
    try:
        content = part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        content = payload.decode(part.get_content_charset() or "utf-8", "replace")
    if part.get_content_type() == "text/html":
        content = html_to_text(content)
    return strip_quoted(str(content))[:BODY_LIMIT]


def parse_alert_message(raw: bytes, uid: int) -> AlertMail | None:
    msg = email.message_from_bytes(raw, policy=policy.default)
    try:
        part = msg.get_body(preferencelist=("html",))  # type: ignore[attr-defined]
        html = part.get_content() if part is not None else ""
    except Exception:
        html = ""
    if not html:
        return None
    try:
        received = parsedate_to_datetime(_header(msg, "Date"))
        received = received if received.tzinfo else received.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        received = datetime.now(UTC)
    return AlertMail(uid=uid, sender=parseaddr(_header(msg, "From"))[1].strip().lower(),
                     received_at=received.astimezone(UTC), html=str(html))


def gmail_from_query(domains: list[str] | tuple[str, ...]) -> str:
    """Gmail search for mail from any of these domains: from:(linkedin.com OR naukri.com)."""
    return f"from:({' OR '.join(domains)})"


def parse_message(raw: bytes, uid: int, uidvalidity: int) -> IncomingMail:
    msg = email.message_from_bytes(raw, policy=policy.default)
    message_id = _header(msg, "Message-ID") or f"<imap-{uidvalidity}-{uid}@job-search-ai.local>"
    from_name, from_addr = parseaddr(_header(msg, "From"))
    reply_to = parseaddr(_header(msg, "Reply-To"))[1]
    subject = _header(msg, "Subject")
    try:
        received = parsedate_to_datetime(_header(msg, "Date"))
        received = received if received.tzinfo else received.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        received = datetime.now(UTC)
    precedence = _header(msg, "Precedence").lower()
    auto_submitted = _header(msg, "Auto-Submitted").lower()
    return IncomingMail(
        uid=uid,
        uidvalidity=uidvalidity,
        message_id=message_id,
        from_name=from_name.strip(),
        from_addr=from_addr.strip().lower(),
        reply_to=reply_to.strip().lower(),
        subject=subject,
        received_at=received.astimezone(UTC),
        references=_header(msg, "References") or _header(msg, "In-Reply-To"),
        body=extract_body(msg),
        is_bulk=bool(_header(msg, "List-Unsubscribe") or _header(msg, "List-Id"))
        or precedence in ("bulk", "list", "junk"),
        is_auto_reply=auto_submitted.startswith("auto-replied") or bool(_AUTO_REPLY_SUBJECT.match(subject)),
    )


# ------------------------------------------------------------------ IMAP


class MailReader:
    def __init__(self, address: str, app_password: str, host: str = IMAP_HOST, port: int = IMAP_PORT,
                 timeout: float = 30) -> None:
        self._address = address
        self._password = app_password
        self._host = host
        self._port = port
        self._timeout = timeout

    async def fetch_new(self, last_uid: int | None, uidvalidity: int | None) -> FetchResult:
        return await asyncio.to_thread(self._fetch_new, last_uid, uidvalidity)

    async def fetch_alert_mails(self, last_uid: int | None, uidvalidity: int | None,
                                domains: list[str] | tuple[str, ...]) -> AlertFetchResult:
        """New job-alert emails from these sender domains, oldest first (Gmail search, read-only)."""
        return await asyncio.to_thread(self._fetch_alert_mails, last_uid, uidvalidity, domains)

    async def fetch_one(self, uid: int, uidvalidity: int, message_id: str) -> IncomingMail | None:
        """Read one mail again (for a reply draft), so the body never has to be stored."""
        return await asyncio.to_thread(self._fetch_one, uid, uidvalidity, message_id)

    # -- blocking parts, run in a thread

    def _open(self) -> tuple[imaplib.IMAP4_SSL, int, int]:
        conn = imaplib.IMAP4_SSL(self._host, self._port, timeout=self._timeout)
        try:
            conn.login(self._address, self._password)
        except imaplib.IMAP4.error:
            _logout(conn)
            # `from None`: the server's reply is enough, and the password must not reach a traceback.
            raise MailAuthError("Gmail rejected the login (check GMAIL_ADDRESS and GMAIL_APP_PASSWORD)") from None
        try:
            _, data = conn.status("INBOX", "(UIDVALIDITY UIDNEXT)")
            text = (data[0] or b"").decode("ascii", "replace")
            uidvalidity = int(re.search(r"UIDVALIDITY (\d+)", text).group(1))  # type: ignore[union-attr]
            uidnext = int(re.search(r"UIDNEXT (\d+)", text).group(1))  # type: ignore[union-attr]
            conn.select("INBOX", readonly=True)  # EXAMINE: nothing can be marked read or changed
        except Exception:
            _logout(conn)
            raise
        return conn, uidvalidity, uidnext

    def _fetch_new(self, last_uid: int | None, known_validity: int | None) -> FetchResult:
        conn, uidvalidity, uidnext = self._open()
        try:
            if last_uid is None or known_validity != uidvalidity:
                # First check (or Gmail renumbered the inbox): look back one day only, not the whole history.
                cutoff = datetime.now(UTC) - timedelta(hours=FIRST_RUN_HOURS)
                uids = _search(conn, "SINCE", imap_date(cutoff - timedelta(days=1)))[-MAX_PER_CHECK:]
                mails = [m for m in self._fetch_many(conn, uids, uidvalidity) if m.received_at >= cutoff]
                return FetchResult(mails, uidvalidity, max([uidnext - 1, *uids]))
            # "n:*" always returns the newest mail, even when it is older than n, so filter again.
            uids = [u for u in _search(conn, "UID", f"{last_uid + 1}:*") if u > last_uid][:MAX_PER_CHECK]
            return FetchResult(self._fetch_many(conn, uids, uidvalidity), uidvalidity, uids[-1] if uids else last_uid)
        finally:
            _logout(conn)

    def _fetch_alert_mails(self, last_uid: int | None, known_validity: int | None,
                           domains: list[str] | tuple[str, ...]) -> AlertFetchResult:
        conn, uidvalidity, uidnext = self._open()
        try:
            query = gmail_from_query(domains)
            if last_uid is None or known_validity != uidvalidity:
                uids = _search(conn, "X-GM-RAW", f"{query} newer_than:{ALERT_FIRST_RUN_DAYS}d")[-MAX_ALERT_MAILS:]
                done_up_to = max([uidnext - 1, *uids])
            else:
                found = [u for u in _search(conn, "UID", f"{last_uid + 1}:*", "X-GM-RAW", query) if u > last_uid]
                uids = found[:MAX_ALERT_MAILS]
                # Everything up to UIDNEXT has been searched; only a cut-off list must resume mid-way.
                done_up_to = uids[-1] if len(found) > MAX_ALERT_MAILS else max([last_uid, uidnext - 1, *uids])
            mails: list[AlertMail] = []
            for uid in uids:
                try:
                    _, data = conn.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{ALERT_FETCH_BYTES}>)")
                    raw = next((part[1] for part in data or [] if isinstance(part, tuple) and len(part) > 1), None)
                    mail = parse_alert_message(raw, uid) if raw else None
                except imaplib.IMAP4.abort:
                    raise
                except Exception:  # one unreadable mail must not block the rest
                    logger.warning("Could not read job-alert mail UID %s", uid, exc_info=True)
                    continue
                if mail:
                    mails.append(mail)
            return AlertFetchResult(mails, uidvalidity, done_up_to)
        finally:
            _logout(conn)

    def _fetch_one(self, uid: int, known_validity: int, message_id: str) -> IncomingMail | None:
        conn, uidvalidity, _ = self._open()
        try:
            if uidvalidity == known_validity:
                mail = _fetch(conn, uid, uidvalidity)
                if mail and mail.message_id == message_id:
                    return mail
            uids = _search(conn, "HEADER", "Message-ID", message_id)
            return _fetch(conn, uids[-1], uidvalidity) if uids else None
        finally:
            _logout(conn)

    def _fetch_many(self, conn: imaplib.IMAP4_SSL, uids: list[int], uidvalidity: int) -> list[IncomingMail]:
        mails = []
        for uid in uids:
            try:
                mail = _fetch(conn, uid, uidvalidity)
            except imaplib.IMAP4.abort:
                raise
            except Exception:  # one unreadable mail must not block the rest
                logger.warning("Could not read mail UID %s", uid, exc_info=True)
                continue
            if mail:
                mails.append(mail)
        return mails


def _search(conn: imaplib.IMAP4_SSL, *criteria: str) -> list[int]:
    quoted = [f'"{c}"' if " " in c or "<" in c else c for c in criteria]
    _, data = conn.uid("SEARCH", None, *quoted)
    return sorted(int(x) for x in (data[0] or b"").split())


def _fetch(conn: imaplib.IMAP4_SSL, uid: int, uidvalidity: int) -> IncomingMail | None:
    _, data = conn.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{FETCH_BYTES}>)")
    raw = next((part[1] for part in data or [] if isinstance(part, tuple) and len(part) > 1), None)
    return parse_message(raw, uid, uidvalidity) if raw else None


def _logout(conn: imaplib.IMAP4_SSL) -> None:
    try:
        conn.logout()
    except Exception:
        pass
