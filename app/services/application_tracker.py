"""Link a new email to the job application it is about, so you see application updates live.

In order of certainty:
1. a reply to the application email the bot sent (its Message-ID is in the reply's References);
2. mail from the exact address the application went to;
3. mail from the company's own domain (acme.com for an application to hr@acme.com, or for "Acme");
4. the company's name in the sender's name ("Acme Hiring Team"), or in a subject about your
   application ("Your application was viewed by Acme", "Interview with Acme").
"""

from __future__ import annotations

import re

from app.models.application import Application

_MESSAGE_ID = re.compile(r"<[^<>\s]+>")
_ABOUT_APPLICATION = re.compile(
    r"\b(application|applied|applying|candidacy|candidate|interview\w*|assessment|shortlist\w*|offer|"
    r"next steps?|your profile|thank you for)\b",
    re.IGNORECASE,
)
# Addresses anyone can have: a matching domain here says nothing about the company.
FREE_MAIL = (
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "ymail.com", "outlook.com", "hotmail.com",
    "live.com", "msn.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "rediffmail.com",
    "zohomail.in", "gmx.com",
)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
# Words that make up company names but identify nobody ("Tech", "Solutions", "India Pvt Ltd").
_GENERIC = {
    "the", "and", "of", "inc", "ltd", "llc", "pvt", "private", "limited", "corp", "corporation", "co", "company",
    "group", "india", "global", "technologies", "technology", "tech", "solutions", "services", "software",
    "systems", "labs", "consulting", "digital", "it", "hr", "careers", "jobs",
}
MIN_NAME_LENGTH = 4  # "C5i" is too short to find safely in a sender name


def _compact(text: str) -> str:
    return _NON_ALNUM.sub("", text.lower())


def _words(text: str) -> str:
    return f" {_NON_ALNUM.sub(' ', text.lower()).strip()} "


def _company_key(company: str) -> str:
    """'Acme Technologies Pvt Ltd' -> 'acme'; '' when nothing distinctive is left."""
    words = [w for w in _NON_ALNUM.sub(" ", company.lower()).split() if w not in _GENERIC]
    key = " ".join(words)
    return key if len(key.replace(" ", "")) >= MIN_NAME_LENGTH else ""


def _domain_label(address: str) -> str:
    """'jobs@mail.acme.co.in' -> 'acme' (the name part of the domain)."""
    domain = address.rpartition("@")[2].lower()
    parts = [p for p in domain.split(".") if p]
    while len(parts) > 1 and parts[-1] in ("com", "in", "co", "io", "ai", "org", "net", "tech", "dev", "app", "us", "uk"):
        parts.pop()
    return parts[-1] if parts else ""


def _is_free_mail(address: str) -> bool:
    domain = address.rpartition("@")[2].lower()
    return domain in FREE_MAIL


def find_application(applications: list[Application], *, from_addr: str, from_name: str, subject: str,
                     references: str) -> Application | None:
    """The application this mail is about, newest first among equally good matches, or None."""
    from_addr = from_addr.strip().lower()
    ids = set(_MESSAGE_ID.findall(references or ""))
    if ids:
        for app in applications:
            if app.message_id and app.message_id in ids:
                return app
    for app in applications:
        if app.to_email and app.to_email.lower() == from_addr:
            return app

    sender_domain = from_addr.rpartition("@")[2]
    if sender_domain and not _is_free_mail(from_addr):
        for app in applications:
            if app.to_email and not _is_free_mail(app.to_email) and app.to_email.lower().endswith("@" + sender_domain):
                return app
        label = _domain_label(from_addr)
        for app in applications:
            key = _company_key(app.company)
            if key and len(label) >= MIN_NAME_LENGTH and _compact(key) == label:
                return app

    name_words, subject_words = _words(from_name), _words(subject)
    about_application = bool(_ABOUT_APPLICATION.search(subject))
    for app in applications:
        key = _company_key(app.company)
        if not key:
            continue
        if f" {key} " in name_words or (about_application and f" {key} " in subject_words):
            return app
    return None


def application_label(app: Application) -> str:
    """'Full Stack Developer at Acme' for alerts."""
    return f"{app.title} at {app.company}" if app.company else app.title
