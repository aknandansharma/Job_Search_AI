"""Live application updates: new mail is linked to the job application it is about."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from app.bot.formatters import format_applied, format_mail_alert
from app.models.application import Application, ApplicationStatus, ApplyMethod
from app.models.mail import MailCategory, MailClassification, MailStatus
from app.services.ai_client import AIQuotaError
from app.services.application_tracker import find_application
from app.services.mail_reader import FetchResult
from app.services.mail_watcher import MailWatcher
from tests.fakes import FakeDB, make_incoming, make_job, make_profile, make_services

NOW = datetime.now(UTC)


def application(company="Acme Tech", to_email=None, message_id=None, title="Full Stack Developer", **extra):
    return Application(fingerprint=f"fp-{company}-{title}", job_id="company:1", title=title, company=company,
                       url="https://jobs.lever.co/acme/1", method=ApplyMethod.EMAIL if to_email else ApplyMethod.SITE,
                       status=ApplicationStatus.SENT if to_email else ApplicationStatus.MARKED, to_email=to_email,
                       message_id=message_id, applied_at=NOW, **extra)


EMAILED = application("Acme Tech", to_email="hr@acmetech.in", message_id="<app1@gmail.com>")
ON_SITE = application("Rubrik", title="Software Engineer")
GMAIL_RECRUITER = application("Small Startup", to_email="smallstartup.hr@gmail.com", message_id="<app2@gmail.com>")
APPS = [EMAILED, ON_SITE, GMAIL_RECRUITER]


@pytest.mark.parametrize(
    ("mail", "expected"),
    [
        # a reply to the email the bot sent, from anyone
        ({"from_addr": "priya@other.com", "references": "<x@y> <app1@gmail.com>"}, EMAILED),
        # the address the application went to, even a free-mail one
        ({"from_addr": "smallstartup.hr@gmail.com"}, GMAIL_RECRUITER),
        # someone else at the company's domain
        ({"from_addr": "priya@acmetech.in"}, EMAILED),
        # the company's own domain, for an application made on its site
        ({"from_addr": "talent@rubrik.com", "subject": "Hello"}, ON_SITE),
        # an ATS or job site naming the company
        ({"from_addr": "no-reply@us.greenhouse-mail.io", "from_name": "Rubrik Hiring Team"}, ON_SITE),
        ({"from_addr": "jobs-noreply@linkedin.com", "subject": "Your application was viewed by Rubrik"}, ON_SITE),
        # not about an application
        ({"from_addr": "news@linkedin.com", "subject": "Rubrik is hiring: 20 new jobs"}, None),
        ({"from_addr": "friend@gmail.com", "subject": "Your application"}, None),
        ({"from_addr": "hr@othercompany.com", "subject": "Interview invitation"}, None),
    ],
)
def test_find_application(mail, expected):
    fields = {"from_addr": "", "from_name": "", "subject": "", "references": "", **mail}
    assert find_application(APPS, **fields) == expected


def test_generic_or_short_company_names_never_match_by_name():
    apps = [application("Tech Solutions Pvt Ltd"), application("C5i")]
    assert find_application(apps, from_addr="x@y.com", from_name="Tech Solutions", subject="Your application at C5i",
                            references="") is None


# ------------------------------------------------------------------ the watcher


class FakeReader:
    def __init__(self, mails):
        self.mails = mails

    async def fetch_new(self, last_uid, uidvalidity):
        return FetchResult(list(self.mails), 7, max(m.uid for m in self.mails))

    async def fetch_one(self, uid, uidvalidity, message_id):
        return None


async def watcher_with(mails):
    services = make_services(FakeDB())
    job = make_job(company="Rubrik", title="Software Engineer", source="company")
    await services.jobs.insert_new([job])
    await services.applications.mark_applied_on_site(job)
    watcher = MailWatcher(FakeReader(mails), services.mails, services.state, services.ai, "me@gmail.com",
                          services.applications)
    return dataclasses.replace(services, mail_watcher=watcher), job


async def test_portal_mail_about_your_application_is_alerted_and_recorded():
    viewed = make_incoming(uid=1, message_id="<v@li>", from_addr="jobs-noreply@linkedin.com", from_name="LinkedIn",
                           subject="Your application was viewed by Rubrik", is_bulk=True)
    blast = make_incoming(uid=2, message_id="<b@li>", from_addr="jobs-noreply@linkedin.com", from_name="LinkedIn",
                          subject="30 new jobs for you", is_bulk=True)
    services, job = await watcher_with([viewed, blast])
    services.ai.complete_json = AsyncMock(return_value=MailClassification(
        category=MailCategory.OTHER, summary="Rubrik viewed your application.", important=False))

    alerts = await services.mail_watcher.check(make_profile())
    assert [m.message_id for m in alerts] == ["<v@li>"]  # the blast is still skipped, without AI
    (alert,) = alerts
    assert alert.important and alert.application_label == "Software Engineer at Rubrik"
    assert alert.application_fp == job.fingerprint
    assert services.ai.complete_json.await_count == 1

    app = await services.applications.get(job.fingerprint)
    assert (app.last_update, app.updates) == (MailCategory.OTHER, 1) and app.last_update_at is not None

    text = format_mail_alert(alert, services.settings.tz)
    assert "📌 About your application: <b>Software Engineer at Rubrik</b>" in text
    listing = format_applied([app], {"site": 1}, services.settings.tz)
    assert "📩 Recruiter mail ·" in listing


async def test_application_mail_is_alerted_even_without_ai_credits():
    reply = make_incoming(uid=1, message_id="<r@rubrik>", from_addr="talent@rubrik.com", from_name="Asha",
                          subject="Next steps")
    services, job = await watcher_with([reply])
    services.ai.complete_json = AsyncMock(side_effect=AIQuotaError("no credits"))
    (alert,) = await services.mail_watcher.check(make_profile())
    assert alert.status == MailStatus.ALERTED and alert.application_fp == job.fingerprint
    assert "out of credits" in alert.summary


async def test_your_own_mail_is_never_linked():
    mine = make_incoming(uid=1, message_id="<me@gmail>", from_addr="me@gmail.com", subject="Rubrik application")
    services, _ = await watcher_with([mine])
    services.ai.complete_json = AsyncMock()
    assert await services.mail_watcher.check(make_profile()) == []
    services.ai.complete_json.assert_not_awaited()
