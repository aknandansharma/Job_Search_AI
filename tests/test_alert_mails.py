"""Jobs from job-alert emails (LinkedIn, Naukri, Hirist...): parsing, the source, and card scoring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import pytest

from app.db.repositories import StateRepository
from app.models.job import CARD_SOURCE
from app.services.mail_reader import AlertFetchResult, AlertMail, gmail_from_query, parse_alert_message
from app.services.matcher import score_job
from app.sources.alert_mails import (
    ALERT_SENDERS,
    LAST_UID_KEY,
    UIDVALIDITY_KEY,
    AlertMailSource,
    link_skills,
    parse_alert_mail,
)
from app.sources.base import is_tech_title
from tests.fakes import FakeDB, make_job, make_profile, raw_mail

NOW = datetime.now(UTC)

# Shaped like the real emails: each job is a table card; links carry tracking parameters.
NAUKRI_HTML = """
<html><body><table>
<tr><td><a href="https://www.naukri.com/?utm_campaign=jobs"><img alt="Naukri"></a></td></tr>
<tr><td><table>
  <tr><td><a href="https://www.naukri.com/jd/job-listings-mern-stack-developer-acme-tech-pune-2-to-5-years-041226022260?src=mail&amp;utm_medium=email">MERN Stack Developer</a></td></tr>
  <tr><td>Acme Tech</td></tr><tr><td>3.9</td></tr><tr><td>Pune(Hinjewadi Phase...</td></tr>
</table></td></tr>
<tr><td><table>
  <tr><td><a href="https://www.naukri.com/jd/job-listings-react-developer-beta-labs-bareilly-1-to-3-years-050126008955?src=mail">React Developer</a></td></tr>
  <tr><td>Beta Labs...</td></tr><tr><td>Bareilly</td></tr>
</table></td></tr>
<tr><td><a href="http://communication.naukri.com/unsubscribe/?data=abc">Unsubscribe</a></td></tr>
</table></body></html>
"""

_HIRIST_JOB = "https://www.hirist.com/j/xneeti-full-stack-developer-node-jsreact-js-1688455?ref=ep&utm_source=email"
HIRIST_HTML = f"""
<html><body><div>
<a href="https://postoffice.hirist.com/CL0/{quote(_HIRIST_JOB, safe='')}/1/0101abc=">
  <div><p>Full Stack Developer</p><p>Xneeti Tech &nbsp;·&nbsp; 3-6 Yrs &nbsp;·&nbsp; Gurgaon/Gurugram</p></div>
</a>
<a href="https://postoffice.hirist.com/CL0/https:%2F%2Fhirist.onelink.me%2Fapp/1/0101">Get the app</a>
</div></body></html>
"""

LINKEDIN_HTML = """
<html><body><table>
<tr><td><table><tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc%3D%3D&amp;refId=x&amp;trk=eml-job_card">Senior Node.js Engineer</a>
  <p>Gamma Systems · Bengaluru, Karnataka, India (On-site)</p><p>Actively recruiting</p><p>Full-time</p>
</td></tr></table></td></tr>
<tr><td><table><tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/4012345679/?trackingId=def">Backend Engineer</a>
  <p>Delta · India (Remote)</p><p>Be an early applicant</p>
</td></tr></table></td></tr>
<tr><td><table><tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/4012345680/?trackingId=ghi">Frontend Engineer</a>
  <p>Omega Pte · Singapore</p>
</td></tr></table></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/search?keywords=node">See all jobs</a></td></tr>
</table></body></html>
"""


# ------------------------------------------------------------------ parsing


def test_naukri_cards():
    first, second = parse_alert_mail(NAUKRI_HTML, NOW)
    assert first.source == CARD_SOURCE and first.job_id == "alerts:naukri-041226022260"
    assert (first.title, first.company, first.location) == ("MERN Stack Developer", "Acme Tech", "Pune")
    assert first.url == ("https://www.naukri.com/jd/job-listings-mern-stack-developer-acme-tech-pune-2-to-5-years-"
                         "041226022260")  # tracking dropped
    assert "2-5 years" in first.description  # experience from the link
    assert first.publisher == "Naukri" and first.apply_links[0].url == first.url
    assert first.posted_at == NOW and first.tags == ["MERN"]
    # A town outside the city list is still in India on an Indian job site; "..." is cut from names.
    assert (second.company, second.location) == ("Beta Labs", "Bareilly")


def test_hirist_card_inside_a_tracking_redirect():
    (job,) = parse_alert_mail(HIRIST_HTML, NOW)
    assert job.url == "https://www.hirist.com/j/xneeti-full-stack-developer-node-jsreact-js-1688455"
    assert (job.title, job.company, job.location) == ("Full Stack Developer", "Xneeti Tech", "Gurgaon/Gurugram")
    assert "3-6 Yrs" in job.description and job.tags == ["Node.js", "React.js"]


def test_linkedin_cards_drop_jobs_abroad():
    jobs = parse_alert_mail(LINKEDIN_HTML, NOW)
    assert [j.title for j in jobs] == ["Senior Node.js Engineer", "Backend Engineer"]  # Singapore dropped
    gamma, delta = jobs
    assert gamma.url == "https://www.linkedin.com/jobs/view/4012345678/"
    assert (gamma.company, gamma.location, gamma.is_remote) == ("Gamma Systems", "Bengaluru, Karnataka, India", False)
    assert (delta.company, delta.location, delta.is_remote) == ("Delta", "India", True)


def test_mail_without_job_links_gives_nothing():
    assert parse_alert_mail("<html><body><a href='https://www.linkedin.com/feed'>Feed</a></body></html>", NOW) == []


@pytest.mark.parametrize(
    ("url", "skills"),
    [
        ("https://www.hirist.com/j/a-full-stack-software-engineer-javareact-js-3-6-yrs-1687824", ["Java", "React.js"]),
        ("https://www.hirist.com/j/b-engineer-pythontypescript-1", ["Python", "TypeScript"]),
        ("https://www.hirist.com/j/javascript-developer-12345", ["JavaScript"]),
        ("https://www.linkedin.com/jobs/view/4012345678/", []),
    ],
)
def test_link_skills(url, skills):
    assert link_skills(url) == skills


def test_alert_message_keeps_only_the_html():
    raw = raw_mail(subject="New jobs", sender="Naukri <naukrialerts@naukri.com>", html=True,
                   body="<p>Jobs for you</p>")
    mail = parse_alert_message(raw, uid=9)
    assert mail.uid == 9 and mail.sender == "naukrialerts@naukri.com" and "Jobs for you" in mail.html


def test_gmail_query_names_the_job_senders():
    query = gmail_from_query(ALERT_SENDERS)
    assert query.startswith("from:(jobalerts-noreply@linkedin.com OR ") and " OR naukri.com OR " in query


# ------------------------------------------------------------------ the source


class FakeAlertReader:
    def __init__(self, mails):
        self.mails = mails
        self.calls: list[tuple] = []

    async def fetch_alert_mails(self, last_uid, uidvalidity, domains):
        self.calls.append((last_uid, uidvalidity, tuple(domains)))
        return AlertFetchResult(list(self.mails), 7, max((m.uid for m in self.mails), default=last_uid or 0))


async def test_source_reads_new_alert_mails_and_remembers_where_it_stopped():
    state = StateRepository(FakeDB())
    mails = [AlertMail(uid=5, sender="naukrialerts@naukri.com", received_at=NOW - timedelta(hours=2), html=NAUKRI_HTML),
             AlertMail(uid=6, sender="info@hirist.com", received_at=NOW, html=HIRIST_HTML)]
    reader = FakeAlertReader(mails)
    source = AlertMailSource(reader, state)
    jobs = await source.search(["Dev"], [])
    assert [j.publisher for j in jobs] == ["Naukri", "Naukri", "Hirist"]
    assert jobs[0].posted_at == NOW - timedelta(hours=2)  # the email's time is the job's time
    assert reader.calls[0][:2] == (None, None) and await state.get(LAST_UID_KEY) == 6
    assert await state.get(UIDVALIDITY_KEY) == 7

    reader.mails = []
    assert await source.search(["Dev"], []) == []
    assert reader.calls[1][:2] == (6, 7)  # the next check starts after the last email


async def test_one_broken_email_does_not_lose_the_others(monkeypatch):
    from app.sources import alert_mails

    real = alert_mails.parse_alert_mail
    monkeypatch.setattr(alert_mails, "parse_alert_mail",
                        lambda html, at: (_ for _ in ()).throw(ValueError("odd")) if "BROKEN" in html else real(html, at))
    mails = [AlertMail(uid=1, sender="x@naukri.com", received_at=NOW, html="BROKEN"),
             AlertMail(uid=2, sender="info@hirist.com", received_at=NOW, html=HIRIST_HTML)]
    jobs = await AlertMailSource(FakeAlertReader(mails), StateRepository(FakeDB())).search([], [])
    assert [j.publisher for j in jobs] == ["Hirist"]


# ------------------------------------------------------------------ scoring a card


def card(title, description="Acme · Pune · 2-5 years", **extra):
    return make_job(source=CARD_SOURCE, title=title, description=description, **extra)


@pytest.mark.parametrize(
    ("title", "tags", "expected"),
    [
        ("Full Stack Developer", [], 75),  # your role: title + experience
        ("MERN Stack Developer", [], 100),  # MERN = MongoDB, Express, React, Node.js: your skills
        ("Full Stack Developer", ["Node.js", "React.js"], 100),  # skills from the job's link
        ("Full Stack Software Engineer", [], 42),  # most of a role's words
        ("Java Developer", [], 30),  # only "developer" in common: stays below the bar
        ("Software Development Instructor", [], 15),  # not a tech job
        ("Real Estate Agent", [], 15),
    ],
)
def test_card_scores(title, tags, expected):
    assert score_job(card(title, tags=tags), make_profile()).score == expected


def test_a_full_post_is_still_scored_on_its_whole_text():
    job = make_job(title="Java Developer", description="Java, Spring. 2-4 years.")
    assert score_job(job, make_profile()).score == round(25 * 0.5 + 15)


@pytest.mark.parametrize(
    ("title", "tech"),
    [("Senior Software Engineer", True), ("SDE-1", True), ("MERN Stack Developer", True), ("Data Analyst", True),
     ("QA Automation Engineer", True), ("Sales Engineer", False), ("Technical Recruiter", False),
     ("Account Manager", False), ("Software Development Instructor", False), ("Marketing Manager", False)],
)
def test_is_tech_title(title, tech):
    assert is_tech_title(title) is tech
