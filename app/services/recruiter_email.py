"""Find the address a job post asks you to apply to ("share your CV at hr@acme.com").

Only an address that the post clearly offers for applications is used: job-board, no-reply and
legal/accessibility addresses are never picked, and neither is an address whose own sentence is
about something else ("if you need an accommodation, contact hr@acme.com"), because an
application sent there is wasted or unwelcome.
"""

from __future__ import annotations

import re

_EMAIL = re.compile(r"(?<![\w.%+-])[a-z0-9][a-z0-9._%+-]{0,63}@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}(?![\w-])", re.I)
_CONTEXT = re.compile(
    r"resume|résumé|\bcv\b|\bapply|application|\bsend\b|\bshare\b|\bmail\b|e-mail|email|contact|reach out|"
    r"interested|write to|\bhr\b|recruit|hiring|talent|career|\bjobs?\b|candidate|forward|\bdrop\b",
    re.I,
)
CONTEXT_WINDOW = 150  # characters before and after the address

# Addresses on these domains belong to job boards and tools, not to the hiring team.
_BLOCKED_DOMAINS = (
    "linkedin.com", "naukri.com", "indeed.com", "glassdoor.com", "glassdoor.co.in", "google.com",
    "monster.com", "foundit.in", "shine.com", "instahyre.com", "cutshort.io", "wellfound.com", "angel.co",
    "iimjobs.com", "hirist.com", "hirist.tech", "apna.co", "workindia.in", "timesjobs.com", "freshersworld.com",
    "internshala.com", "ziprecruiter.com", "simplyhired.com", "careerbuilder.com", "dice.com", "greenhouse.io",
    "lever.co", "ashbyhq.com", "smartrecruiters.com", "workday.com", "myworkdayjobs.com", "remotive.com",
    "remoteok.com", "example.com", "example.org", "example.in", "domain.com", "company.com", "yourcompany.com",
    "email.com", "test.com", "sentry.io", "wixpress.com",
)
# Local parts that are never a recruiter. Words in _BLOCKED_ANYWHERE are blocked wherever they sit
# (candidate_accessibility@, careers-privacy@), common words only at the start (support.india@),
# and very short ones only as the whole local part (pr@ is the press office, pr.sharma@ a person).
_BLOCKED_ANYWHERE = (
    r"no-?reply|no_reply|do-?not-?reply|donotreply|mailer-daemon|postmaster|privacy|abuse|accommodations?|"
    r"accessibility|eeo|legal|unsubscribe|dataprotection|dpo|gdpr|compliance|ethics|whistleblow\w*|fraud|scam"
)
_BLOCKED_START = (
    r"security|support|help|billing|invoices?|payroll|benefits|press|media|investors?|feedback|admin|webmaster"
)
_BLOCKED_EXACT = r"pr|ir|ada"
_BLOCKED_LOCAL = re.compile(
    rf"^(?:{_BLOCKED_EXACT})$|^(?:{_BLOCKED_START})(?:[._+-].*)?$|(?:^|[._+-])(?:{_BLOCKED_ANYWHERE})(?:[._+-]|$)",
    re.I,
)
# An address in a sentence about these is for something other than applying, even when the
# sentence also says "application" ("to request an accommodation during the application process,
# email hr@acme.com").
_NOT_FOR_APPLYING = re.compile(
    r"accommodat|disabilit|accessib|reasonable adjustment|\beeo\b|equal (?:employment )?opportunit|privacy|"
    r"personal (?:data|information)|data protection|gdpr|fraud|scam|phishing|unsubscribe",
    re.I,
)
_SENTENCE_END = re.compile(r"[.!?;](?=\s|$)|\n")
SENTENCE_LIMIT = 300  # characters searched on each side for the sentence's ends

_RECRUITING_LOCAL = re.compile(r"hr|career|job|recruit|hiring|talent|people|resume|\bcv|apply|^ta[._-]", re.I)


def is_usable_recipient(address: str) -> bool:
    """A real-looking address that isn't a job board, a placeholder or an automated mailbox."""
    address = address.strip().lower()
    if not _EMAIL.fullmatch(address):
        return False
    local, _, domain = address.rpartition("@")
    if _BLOCKED_LOCAL.search(local):
        return False
    return not any(domain == d or domain.endswith("." + d) for d in _BLOCKED_DOMAINS)


def _sentence(text: str, start: int, end: int) -> str:
    """The sentence holding text[start:end], without the address itself."""
    before = text[max(0, start - SENTENCE_LIMIT) : start]
    last = None
    for last in _SENTENCE_END.finditer(before):
        pass
    if last is not None:
        before = before[last.end() :]
    after = text[end : end + SENTENCE_LIMIT]
    stop = _SENTENCE_END.search(after)
    if stop is not None:
        after = after[: stop.start()]
    return f"{before} {after}"


def find_apply_email(text: str) -> str | None:
    """The best application address in a job post, or None.

    An address counts only if the words around it are about applying (resume, CV, apply, HR...)
    or the address itself is a recruiting mailbox (hr@, careers@, jobs@...), and never if its own
    sentence is about accommodations, privacy, fraud and the like.
    """
    if not text or "@" not in text:
        return None
    best: tuple[int, int, str] | None = None
    for match in _EMAIL.finditer(text):
        address = match.group(0).lower().rstrip(".")
        if not is_usable_recipient(address) or _NOT_FOR_APPLYING.search(_sentence(text, match.start(), match.end())):
            continue
        around = text[max(0, match.start() - CONTEXT_WINDOW) : match.end() + CONTEXT_WINDOW]
        local = address.partition("@")[0]
        score = (2 if _CONTEXT.search(around.replace(match.group(0), " ")) else 0) + (
            1 if _RECRUITING_LOCAL.search(local) else 0
        )
        if score and (best is None or score > best[0]):
            best = (score, match.start(), address)
    return best[2] if best else None
