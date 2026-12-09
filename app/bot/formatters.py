"""Telegram message text (HTML parse mode) and keyboards."""

from __future__ import annotations

from datetime import datetime, timedelta
from html import escape
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup

from app.models.application import Application, ApplyMethod
from app.models.job import PASTED_SOURCE, POST_SOURCE, Job, JobStatus
from app.models.mail import MailCategory, MailStatus, StoredMail
from app.models.profile import Profile
from app.services.mail_sender import reply_subject
from app.sources.hiring_posts import excerpt, poster_name

if TYPE_CHECKING:
    from app.services.job_search import SearchOutcome

# The menu under the message box (a reply keyboard). Tapping a button sends its text.
MENU_FIND = "🔎 Find new jobs"
MENU_LIST = "📋 Job list"
MENU_NEWEST = "🆕 Newest jobs"
MENU_APPLIED = "📌 Applied jobs"
MENU_SAVED = "⭐ Saved jobs"
MENU_PROFILE = "👤 Profile"
MENU_HELP = "❓ Help"
MENU_LABELS = (MENU_FIND, MENU_NEWEST, MENU_LIST, MENU_APPLIED, MENU_SAVED, MENU_PROFILE, MENU_HELP)
MENU_VERSION = 3  # bump when the menu changes, so the bot shows it once after an update


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[MENU_FIND, MENU_NEWEST], [MENU_LIST, MENU_APPLIED], [MENU_SAVED, MENU_PROFILE, MENU_HELP]],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Tap a button or type a command",
    )


WELCOME_TEXT = (
    "👋 <b>Hi! I'm your Job Search AI assistant.</b>\n\n"
    "Here's how to start:\n"
    "1. Send me your resume as a <b>PDF</b>. I'll read your roles, skills and experience, "
    "and attach it when you apply by email.\n"
    "2. Check the result with /profile and fix anything with the /set commands.\n"
    "3. Tap <b>🔎 Find new jobs</b>: jobs from company career pages and from the job-alert emails "
    "LinkedIn, Naukri and Hirist send to your Gmail, each with an <b>Apply</b> button. New matches then "
    "arrive on their own every 30 minutes (/alerts).\n"
    "4. <b>📋 Job list</b> shows your best recent matches, <b>🆕 Newest jobs</b> every tech job in India "
    "newest first, and <b>📌 Applied jobs</b> where you applied and what came back.\n"
    "5. Recruiter mails from your Gmail are summarised here, with reply drafts that are "
    "only sent when you tap Send (/mail).\n\n"
    "Send /help to see all commands."
)

WHATS_NEW_TEXT = (
    "🆕 <b>New: live jobs and application updates</b>\n\n"
    "• <b>LinkedIn, Naukri, Hirist, Instahyre…</b> I now read the job-alert emails these sites send to "
    "your Gmail and turn each job into a card with an Apply button. Turn on job alerts on each site "
    "with this Gmail address (see /help), and new jobs reach you here within 30 minutes.\n"
    "• <b>LinkedIn \"we're hiring\" posts</b> from the last week, found by web search. Many have the "
    "recruiter's email, so 📧 Apply by email sends your resume straight to them.\n"
    "• <b>Paste any hiring post</b> here (from LinkedIn, WhatsApp, Telegram…) and I'll turn it into a job "
    "you can apply to by email.\n"
    "• I search every <b>30 minutes</b> now, and 49 company career pages (Bosch, Freshworks, Swiggy, "
    "Zscaler, Experian…).\n"
    "• <b>🆕 Newest jobs</b>: every tech job in India from the last 3 days, newest first.\n"
    "• <b>Application updates</b>: when a company replies, invites you or views your application, the "
    "alert says which application it's about, and 📌 Applied jobs shows the latest news.\n\n"
    "Use the buttons below the message box."
)

HELP_TEXT = (
    "<b>Commands</b>\n\n"
    "📄 <i>Send a PDF</i>: parse your resume\n"
    "/profile: show your profile\n"
    "/setrole Full Stack Developer, Node.js Developer: replace roles\n"
    "/setexp 3: set years of experience\n"
    "/setskills Node.js, React, MongoDB: replace skills\n"
    "/setlocation Kolkata, Bengaluru, Remote: replace locations\n"
    "/jobs: search for new matching jobs now\n"
    "/list: your best recent matches, to open and apply\n"
    "/newest: every tech job in India from the last 3 days, newest first\n"
    "/applied: the jobs you applied to\n"
    "/saved: list the jobs you saved\n"
    "/alerts on|off: automatic job alerts\n"
    "/mail on|off: recruiter-mail alerts from Gmail\n"
    "/stats: jobs and mail counts\n"
    "/cancel: stop editing a reply or application draft\n"
    "/help: show this list\n\n"
    "<b>Hiring posts</b>\n"
    "Paste a \"we're hiring\" post here (with the recruiter's email or the post's link) and I'll make it "
    "a job card with 📧 Apply by email. LinkedIn hiring posts from the last week are also searched for "
    "you automatically.\n\n"
    "<b>LinkedIn and Naukri jobs</b>\n"
    "These sites don't allow bots, but they email you new jobs. Create job alerts on LinkedIn "
    "(Jobs → search → Set alert), Naukri, Hirist and Instahyre with the Gmail address I read, and "
    "I'll turn every alert email into job cards here."
)

# Shown in Telegram's command menu (owner's chat only).
BOT_COMMANDS: list[tuple[str, str]] = [
    ("jobs", "Search for new matching jobs now"),
    ("list", "Best recent matches, to open and apply"),
    ("newest", "Newest tech jobs in India"),
    ("applied", "Jobs you applied to"),
    ("saved", "List saved jobs"),
    ("alerts", "Job alerts on or off"),
    ("mail", "Recruiter-mail alerts on or off"),
    ("stats", "Jobs and mail counts"),
    ("profile", "Show your profile"),
    ("setrole", "Replace roles (comma-separated)"),
    ("setexp", "Set years of experience"),
    ("setskills", "Replace skills (comma-separated)"),
    ("setlocation", "Replace locations (comma-separated)"),
    ("help", "List commands"),
    ("start", "Welcome and quick guide"),
]

NO_PROFILE_TEXT = "No profile yet. Send me your resume as a PDF to create one."


def _join(items: list[str]) -> str:
    return escape(", ".join(items)) if items else "<i>not set</i>"


def _years(value: float) -> str:
    return f"{value:g} year" + ("" if value == 1 else "s")


def format_profile(profile: Profile, tz: ZoneInfo, header: str = "👤 <b>Your profile</b>") -> str:
    exp = _years(profile.total_experience_years)
    if profile.min_exp is not None and profile.max_exp is not None:
        exp += f" (searching {profile.min_exp}–{profile.max_exp} yrs)"
    lines = [
        header,
        "",
        f"<b>Name:</b> {escape(profile.name) if profile.name else '<i>not set</i>'}",
        f"🧑‍💻 <b>Experience:</b> {exp}",
        f"🎯 <b>Roles:</b> {_join(profile.primary_roles)}",
        f"🛠 <b>Skills:</b> {_join(profile.skills)}",
        f"🔑 <b>Keywords:</b> {_join(profile.keywords)}",
        f"📍 <b>Locations:</b> {_join(profile.preferred_locations)}",
        f"🔔 <b>Job alerts:</b> {'on' if profile.alerts_enabled else 'off'}",
        f"📬 <b>Mail alerts:</b> {'on' if profile.mail_enabled else 'off'}",
    ]
    if profile.updated_at:
        lines.append(f"🕒 <b>Updated:</b> {profile.updated_at.astimezone(tz):%d %b %Y, %H:%M %Z}")
    lines += ["", "<i>Change anything with /setrole, /setexp, /setskills or /setlocation.</i>"]
    return "\n".join(lines)


# ---------------------------------------------------------------- jobs (Phase 2)

JOB_CALLBACK_PREFIX = "job"
# Callback data is "job:<code>:<fingerprint>", always under Telegram's 64-byte limit.
# Codes: s/n/a set the status (Save, Not relevant, Applied), v opens a job from the list, e = Apply by email.
STATUS_CODES: dict[str, JobStatus] = {"s": JobStatus.SAVED, "n": JobStatus.NOT_RELEVANT, "a": JobStatus.APPLIED}
_BUTTONS: list[tuple[str, JobStatus, str]] = [
    ("s", JobStatus.SAVED, "⭐ Save"),
    ("n", JobStatus.NOT_RELEVANT, "👎 Not relevant"),
    ("a", JobStatus.APPLIED, "✅ Applied"),
]
PUBLISHER_LABEL_LIMIT = 18
STATUS_TOASTS: dict[JobStatus, str] = {
    JobStatus.SAVED: "Saved ⭐ (see /saved)",
    JobStatus.NOT_RELEVANT: "Marked not relevant 👎",
    JobStatus.APPLIED: "Added to 📌 Applied jobs ✅",
}
_SOURCE_HOMES = {
    "adzuna": "https://www.adzuna.in",
    "remotive": "https://remotive.com",
    "remoteok": "https://remoteok.com",
}
_CURRENCY_SYMBOLS = {"INR": "₹", "USD": "$", "GBP": "£", "EUR": "€"}


def score_badge(score: int) -> str:
    return "🟢" if score >= 75 else "🟡" if score >= 55 else "🟠"


def _compact(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def format_salary(job: Job) -> str | None:
    if job.salary_text:
        return escape(job.salary_text)
    low, high = job.salary_min, job.salary_max
    if not (low or high):
        return None
    approx = "≈" if job.salary_predicted else ""
    if job.currency == "INR":  # Indian salaries read best in lakhs per annum
        parts = [_compact(v / 100_000) for v in (low, high) if v]
        return f"{approx}₹{'–'.join(dict.fromkeys(parts))} LPA"
    symbol = _CURRENCY_SYMBOLS.get(job.currency or "", f"{job.currency or ''} ")
    parts = [f"{_compact(v / 1000)}k" for v in (low, high) if v]
    return f"{approx}{symbol}{'–'.join(dict.fromkeys(parts))}"


def format_age(posted_at: datetime, now: datetime) -> str:
    minutes = max(0, int((now - posted_at).total_seconds() // 60))
    if minutes < 60:
        return "just now" if minutes < 5 else f"{minutes}m ago"
    hours = minutes // 60
    return f"{hours}h ago" if hours < 48 else f"{hours // 24}d ago"


def _link(url: str, text: str) -> str:
    """An HTML link, or plain text when there is no address (a pasted post without one)."""
    return f'<a href="{escape(url, quote=True)}">{escape(text)}</a>' if url else escape(text)


def _source_link(job: Job, label: str) -> str:
    if job.source == POST_SOURCE:
        poster = poster_name(job.url)
        return _link(job.url, "LinkedIn post") + (f" by {escape(poster)}" if poster else "")
    if job.source == PASTED_SOURCE:
        return _link(job.url, "a post you shared")
    if job.source == "company":
        label = f"{job.company or 'Company'} careers"
    if job.source == "jsearch":  # Google for Jobs: name the site the post is on (LinkedIn, Naukri.com...)
        return f'<a href="{escape(job.url, quote=True)}">{escape(job.publisher or label)}</a>'

    # Remotive and Remote OK require a link back to the job's page on their site.
    href = job.url if job.source in ("remotive", "remoteok", "company") else _SOURCE_HOMES.get(job.source)
    return f'<a href="{escape(href, quote=True)}">{escape(label)}</a>' if href else escape(label)


def format_job(job: Job, now: datetime, source_label: str) -> str:
    if job.is_remote:
        place = f"Remote ({escape(job.location)})" if job.location else "Remote"
    else:
        place = escape(job.location) or "Location not listed"
    meta = [f"💰 {salary}"] if (salary := format_salary(job)) else []
    meta += [f"🕒 posted {format_age(job.posted_at, now)}", f"via {_source_link(job, source_label)}"]
    lines = [
        f"{score_badge(job.score)} <b>{job.score}% match</b> · {escape(job.title)}",
        f"🏢 {escape(job.company) or 'Company not listed'} · 📍 {place}",
        " · ".join(meta),
    ]
    if job.matched_skills:
        lines.append(f"Skills matched: {escape(', '.join(job.matched_skills))}")
    if job.source in (POST_SOURCE, PASTED_SOURCE) and job.description:
        lines.append(f"💬 <i>{escape(excerpt(job.description))}</i>")
    if job.apply_email:
        lines.append(f"📧 Recruiter email in the post: {escape(job.apply_email)}")
    return "\n".join(lines)


def _short(text: str, limit: int = PUBLISHER_LABEL_LIMIT) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def apply_link_buttons(job: Job, limit: int = 2) -> list[InlineKeyboardButton]:
    """'Apply on LinkedIn ↗', 'Apply on Naukri.com ↗'... or one 'Apply on the site ↗' for other sources."""
    if job.source in (POST_SOURCE, PASTED_SOURCE):
        if not job.url:
            return []  # a pasted post without a link: Apply by email is the way
        label = "💬 Open the LinkedIn post ↗" if "linkedin.com" in job.url else "🔗 Open the post ↗"
        return [InlineKeyboardButton(label, url=job.url)]
    buttons = [
        InlineKeyboardButton(f"🚀 Apply on {_short(link.publisher)} ↗" if link.publisher else "🚀 Apply ↗", url=link.url)
        for link in job.apply_links[:limit]
    ]
    if not buttons:
        label = "🚀 Apply on the site ↗" if job.source == "company" else "🚀 Open & apply ↗"
        buttons.append(InlineKeyboardButton(label, url=job.url))
    return buttons


def job_keyboard(job: Job) -> InlineKeyboardMarkup:
    """📧 Apply by email (when the post has a recruiter address), the apply links, then the status buttons."""
    rows: list[list[InlineKeyboardButton]] = []
    if job.apply_email and job.status != JobStatus.APPLIED:
        rows.append([InlineKeyboardButton("📧 Apply by email (resume attached)",
                                          callback_data=f"{JOB_CALLBACK_PREFIX}:e:{job.fingerprint}")])
    if links := apply_link_buttons(job):
        rows.append(links)
    rows.append([
        InlineKeyboardButton(
            f"{text} ✓" if job.status == status else text,
            callback_data=f"{JOB_CALLBACK_PREFIX}:{code}:{job.fingerprint}",
        )
        for code, status, text in _BUTTONS
    ])
    return InlineKeyboardMarkup(rows)


def format_search_summary(outcome: SearchOutcome, min_score: int) -> str:
    counts = [f"{r.label} {r.count}" for r in outcome.reports if not (r.skipped or r.error)]
    lines = ["🔎 <b>Job search done</b>"]
    if counts:
        lines.append("Fresh jobs found: " + " · ".join(counts))
    for report in outcome.reports:
        if report.error:
            lines.append(f"⚠️ {escape(report.label)} failed: {escape(report.error)}")
        elif report.skipped:
            lines.append(f"⏭ {escape(report.label)}: {escape(report.skipped)}")
    lines.append("")
    if outcome.jobs:
        shown = len(outcome.jobs)
        lines.append(f"Showing {shown} new match{'es' if shown != 1 else ''} (score ≥ {min_score}), best first.")
        if outcome.more_available:
            lines.append(f"{outcome.more_available} more waiting: send /jobs again to see them.")
    else:
        lines.append("No new matching jobs right now (each job is only sent once). Tap 📋 Job list to see "
                     "your best recent matches again.")
    return "\n".join(lines)


LIST_NUMBERS_PER_ROW = 5


# Where a job came from, for list lines whose source doesn't name a publisher.
_LIST_SOURCE = {"company": "Company careers", "remoteok": "Remote OK", "remotive": "Remotive", "adzuna": "Adzuna",
                POST_SOURCE: "LinkedIn post", PASTED_SOURCE: "Pasted post"}


def _place(job: Job) -> str:
    return "Remote" if job.is_remote else escape(job.location.split(",")[0].strip()) or "India"


LIST_CALLBACK_PREFIX = "jl"  # "jl:<view>:<page>"
LIST_BEST, LIST_NEWEST = "b", "n"
LIST_PAGE_SIZE = 10


def format_job_list(jobs: list[Job], now: datetime, days: int, *, view: str = LIST_BEST, start: int = 0,
                    total: int | None = None) -> str:
    """One page of the job list. `jobs` is the page; `start` is how many came before it."""
    total = len(jobs) if total is None else total
    if not jobs:
        if view == LIST_NEWEST:
            return f"🆕 No tech jobs in India from the last {days} days yet.\nTap 🔎 Find new jobs to search now."
        return (
            f"📋 No matches from the last {days} days yet.\n"
            "Tap 🔎 Find new jobs to search now, or widen your roles with /setrole."
        )
    if view == LIST_NEWEST:
        head = f"🆕 <b>Newest tech jobs in India</b> ({total} from the last {days} days, newest first)"
    else:
        head = f"📋 <b>Your best matches</b> ({total} from the last {days} days, not applied yet)"
    lines = [head, ""]
    for number, job in enumerate(jobs, start=start + 1):
        where = _LIST_SOURCE.get(job.source, "") if job.source in (POST_SOURCE, PASTED_SOURCE) or not job.publisher \
            else escape(job.publisher)
        details = [escape(job.company[:30]) or "?", _place(job), format_age(job.posted_at, now)]
        if where:
            details.append(where)
        if job.apply_email:
            details.append("📧")
        lines.append(f"{number}. {score_badge(job.score)} {job.score}% · {_link(job.url, job.title[:70])}\n"
                     f"     {' · '.join(details)}")
    lines += ["", "Tap a number to open the job with its <b>Apply</b> buttons. 📧 = apply by email."]
    return "\n".join(lines)


def job_list_keyboard(jobs: list[Job], *, view: str = LIST_BEST, page: int = 0, pages: int = 1,
                      start: int = 0) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(str(number), callback_data=f"{JOB_CALLBACK_PREFIX}:v:{job.fingerprint}")
        for number, job in enumerate(jobs, start=start + 1)
    ]
    rows = [buttons[i : i + LIST_NUMBERS_PER_ROW] for i in range(0, len(buttons), LIST_NUMBERS_PER_ROW)]
    paging = []
    if page > 0:
        paging.append(InlineKeyboardButton("◀ Back", callback_data=f"{LIST_CALLBACK_PREFIX}:{view}:{page - 1}"))
    if page + 1 < pages:
        paging.append(InlineKeyboardButton(f"More ▶ ({page + 2}/{pages})",
                                           callback_data=f"{LIST_CALLBACK_PREFIX}:{view}:{page + 1}"))
    if paging:
        rows.append(paging)
    if view == LIST_NEWEST:
        rows.append([InlineKeyboardButton("📋 Best matches", callback_data=f"{LIST_CALLBACK_PREFIX}:{LIST_BEST}:0")])
    else:
        rows.append([InlineKeyboardButton("🆕 Newest tech jobs", callback_data=f"{LIST_CALLBACK_PREFIX}:{LIST_NEWEST}:0")])
    return InlineKeyboardMarkup(rows)


def format_applied(applications: list[Application], counts: dict[str, int], tz: ZoneInfo) -> str:
    total = sum(counts.values())
    if not applications:
        return (
            "📌 You haven't applied to any job yet.\n"
            "Open a job and tap 📧 Apply by email, or apply on the site and tap ✅ Applied."
        )
    lines = [
        f"📌 <b>Applied jobs</b> ({total}: 📧 {counts.get(ApplyMethod.EMAIL.value, 0)} by email · "
        f"🚀 {counts.get(ApplyMethod.SITE.value, 0)} on the site)",
        "",
    ]
    for number, app in enumerate(applications, start=1):
        when = f"{app.applied_at.astimezone(tz):%d %b}" if app.applied_at else ""
        how = f"📧 emailed {escape(app.to_email)}" if app.method == ApplyMethod.EMAIL and app.to_email else (
            f"🚀 on {escape(app.publisher)}" if app.publisher else "🚀 on the site")
        place = "Remote" if app.is_remote else escape(app.location.split(",")[0])
        details = " · ".join(p for p in (escape(app.company[:30]), place, how, when) if p)
        line = f"{number}. {_link(app.url, app.title[:70])}\n     {details}"
        if app.last_update and app.last_update_at:
            emoji, label = MAIL_CATEGORY_LABELS.get(app.last_update, MAIL_CATEGORY_LABELS[MailCategory.OTHER])
            line += f"\n     {emoji} {label} · {app.last_update_at.astimezone(tz):%d %b %H:%M}"
        lines.append(line)
    if total > len(applications):
        lines += ["", f"Showing the latest {len(applications)} of {total}."]
    return "\n".join(lines)


# ---------------------------------------------------------------- apply by email

APP_CALLBACK_PREFIX = "app"
# "app:s:<fingerprint>:<version>" sends that exact draft; t = edit the text yourself, r = AI rewrite, c = cancel.


def format_application_draft(app: Application, *, attachment: str, attachment_kb: int, placeholders: list[str],
                             note: str = "") -> str:
    lines = [
        f"📧 <b>Application email</b> (version {app.draft_version})",
        f"<b>Job:</b> {escape(app.title)}" + (f" · {escape(app.company)}" if app.company else ""),
        f"<b>To:</b> {escape(app.to_email or '')}",
        f"<b>Subject:</b> {escape(app.subject)}",
        f"📎 {escape(attachment)} ({attachment_kb} KB)",
        DRAFT_RULE,
        escape(app.body),
        DRAFT_RULE,
    ]
    if note:
        lines.append(note)
    if placeholders:
        lines.append("⚠️ Fill these in before sending: " + escape(", ".join(placeholders)) + ". Tap ✏️ Edit text.")
    lines.append("Nothing is sent until you tap ✅ Send.")
    return "\n".join(lines)


def application_keyboard(app: Application) -> InlineKeyboardMarkup:
    prefix = f"{APP_CALLBACK_PREFIX}:%s:{app.fingerprint}"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✅ Send with resume", callback_data=f"{prefix % 's'}:{app.draft_version}")],
            [
                InlineKeyboardButton("✏️ Edit text", callback_data=prefix % "t"),
                InlineKeyboardButton("🤖 AI rewrite", callback_data=prefix % "r"),
                InlineKeyboardButton("❌ Cancel", callback_data=prefix % "c"),
            ],
        ]
    )


def format_saved(jobs: list[Job]) -> str:
    if not jobs:
        return "No saved jobs yet. Tap ⭐ Save under a job to keep it here."
    lines = [f"⭐ <b>Saved jobs</b> ({len(jobs)})", ""]
    for number, job in enumerate(jobs, start=1):
        title = escape(job.title[:80])
        where = "Remote" if job.is_remote else escape(job.location.split(",")[0]) or "?"
        company = escape(job.company[:40]) or "Company not listed"
        lines.append(
            f'{number}. <a href="{escape(job.url, quote=True)}">{title}</a> · {company} · {where} · {job.score}%'
        )
    return "\n".join(lines)


# ---------------------------------------------------------------- job alerts (Phase 3)


def format_interval(hours: float) -> str:
    if hours < 1:
        minutes = max(1, round(hours * 60))
        return f"{minutes} minute" + ("" if minutes == 1 else "s")
    return f"{hours:g} hour" + ("" if hours == 1 else "s")


def format_clock(moment: datetime, now: datetime) -> str:
    """'21:30', 'tomorrow 07:00' or '10 Dec 07:00', in the timezone of `moment`."""
    days = (moment.date() - now.astimezone(moment.tzinfo).date()).days
    if days == 0:
        return f"{moment:%H:%M}"
    if days == 1:
        return f"tomorrow {moment:%H:%M}"
    return f"{moment:%d %b %H:%M}"


def format_alert_header(outcome: SearchOutcome, min_score: int) -> str:
    shown = len(outcome.jobs)
    lines = [f"🔔 <b>Job alert:</b> {shown} new match{'es' if shown != 1 else ''} (score ≥ {min_score}), best first."]
    if outcome.more_available:
        lines.append(f"{outcome.more_available} more waiting: send /jobs to see them.")
    if outcome.sources_failed:
        lines.append("⚠️ Not checked this time: " + escape(", ".join(outcome.sources_failed)))
    return "\n".join(lines)


def format_alerts_status(
    *,
    enabled: bool,
    has_roles: bool,
    interval_hours: float,
    next_run: datetime | None,
    quiet_start: int,
    quiet_end: int,
    switched: bool = False,
) -> str:
    if not enabled:
        lead = "🔕 Job alerts are now <b>off</b>." if switched else "🔕 Job alerts are <b>off</b>."
        return f"{lead}\nTurn them on with /alerts on. /jobs still works any time."
    lead = "🔔 Job alerts are now <b>on</b>." if switched else "🔔 Job alerts are <b>on</b>."
    lines = [lead, f"I search every {format_interval(interval_hours)} and send only jobs you haven't seen."]
    if not has_roles:
        lines.append("⚠️ Set your target roles first: send your resume PDF or use /setrole.")
    elif next_run is not None:
        now = datetime.now(next_run.tzinfo)
        when = "in a moment" if next_run - now < timedelta(minutes=2) else f"at {format_clock(next_run, now)}"
        lines.append(f"Next check: {when}.")
    if quiet_start != quiet_end:
        lines.append(f"Quiet hours: {quiet_start:02d}:00–{quiet_end:02d}:00. Jobs found then wait for the morning.")
    lines.append("Turn off with /alerts off.")
    return "\n".join(lines)


# ---------------------------------------------------------------- mail alerts and drafts (Phases 4-5)

MAIL_CALLBACK_PREFIX = "mail"
# Callback data: "mail:<d|i|e|c>:<key>" or "mail:s:<key>:<draft version>", all under 64 bytes.
MAIL_CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    MailCategory.INTERVIEW: ("🗓", "Interview"),
    MailCategory.ASSESSMENT: ("📝", "Assessment"),
    MailCategory.SHORTLISTED: ("🎯", "Shortlisted"),
    MailCategory.OFFER: ("🎉", "Offer"),
    MailCategory.REJECTION: ("📭", "Application update"),
    MailCategory.OTHER: ("📩", "Recruiter mail"),
}
DRAFT_RULE = "──────────"


def format_mail_alert(mail: StoredMail, tz: ZoneInfo) -> str:
    emoji, label = MAIL_CATEGORY_LABELS.get(mail.category, MAIL_CATEGORY_LABELS[MailCategory.OTHER])
    sender = f"{escape(mail.from_name)} ({escape(mail.from_addr)})" if mail.from_name else escape(mail.from_addr)
    received = mail.received_at.astimezone(tz)
    meta = f"🕒 {format_clock(received, datetime.now(tz))}"
    if mail.needs_reply:
        meta += " · ↩️ reply needed"
    lines = [f"{emoji} <b>{label}</b> · {sender}"]
    if mail.application_label:
        lines.append(f"📌 About your application: <b>{escape(mail.application_label)}</b>")
    lines.append(f"<b>Subject:</b> {escape(mail.subject) or '(no subject)'}")
    if mail.summary:
        lines.append(f"<i>{escape(mail.summary)}</i>")
    return "\n".join([*lines, meta])


def mail_alert_keyboard(mail: StoredMail) -> InlineKeyboardMarkup:
    draft = InlineKeyboardButton("✍️ Draft reply", callback_data=f"{MAIL_CALLBACK_PREFIX}:d:{mail.key}")
    if mail.status == MailStatus.IGNORED:
        return InlineKeyboardMarkup([[draft]])
    return InlineKeyboardMarkup([[draft, InlineKeyboardButton("🙈 Ignore", callback_data=f"{MAIL_CALLBACK_PREFIX}:i:{mail.key}")]])


def format_draft(mail: StoredMail, placeholders: list[str]) -> str:
    lines = [
        f"✍️ <b>Reply draft</b> (version {mail.draft_version})",
        f"<b>To:</b> {escape(mail.reply_address)}",
        f"<b>Subject:</b> {escape(reply_subject(mail.subject))}",
        DRAFT_RULE,
        escape(mail.draft),
        DRAFT_RULE,
    ]
    if placeholders:
        lines.append(
            "⚠️ Fill these in before sending: "
            + escape(", ".join(placeholders))
            + "\nTap ✏️ Edit and tell me, for example: <i>I'm free Thu/Fri after 6 pm</i>."
        )
    lines.append("Nothing is sent until you tap ✅ Send.")
    return "\n".join(lines)


def draft_keyboard(mail: StoredMail) -> InlineKeyboardMarkup:
    prefix = f"{MAIL_CALLBACK_PREFIX}:%s:{mail.key}"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Send", callback_data=f"{prefix % 's'}:{mail.draft_version}"),
                InlineKeyboardButton("✏️ Edit", callback_data=prefix % "e"),
                InlineKeyboardButton("❌ Cancel", callback_data=prefix % "c"),
            ]
        ]
    )


GMAIL_SETUP_TEXT = (
    "📭 Gmail isn't set up yet.\n"
    "1. Turn on 2-Step Verification for your Google account.\n"
    "2. Create an app password at myaccount.google.com/apppasswords.\n"
    "3. Put GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env and restart me.\n"
    "IMAP must be on in Gmail settings (Forwarding and POP/IMAP)."
)


def format_mail_status(
    *,
    enabled: bool,
    address: str,
    minutes: float,
    last_check: datetime | None,
    tz: ZoneInfo,
    switched: bool = False,
    pending: int = 0,
) -> str:
    state = "now " if switched else ""
    if not enabled:
        return f"🔕 Mail alerts are {state}<b>off</b>. Turn them on with /mail on."
    lines = [
        f"📬 Mail alerts are {state}<b>on</b> for {escape(address)}.",
        f"I check your inbox every {format_interval(minutes / 60)}. Mails stay unread in Gmail.",
        "Only likely recruiter mails go to the AI; newsletters and job-portal blasts are skipped.",
    ]
    if last_check:
        lines.append(f"Last check: {format_clock(last_check.astimezone(tz), datetime.now(tz))}.")
    elif switched:
        lines.append("Checking now…")
    if pending:
        lines.append(f"⏳ {pending} mail{'s' if pending != 1 else ''} waiting for AI credits; sorted as soon as the AI works.")
    lines.append("Turn off with /mail off.")
    return "\n".join(lines)


def _alerted(mails: dict[str, int]) -> int:
    not_alerted = (MailStatus.SKIPPED.value, MailStatus.PENDING.value)
    return sum(n for status, n in mails.items() if status not in not_alerted)


def format_stats(
    *,
    jobs: dict[str, int],
    mails: dict[str, int],
    ai_calls_today: int,
    last_job_run: datetime | None,
    last_mail_check: datetime | None,
    tz: ZoneInfo,
    applications: dict[str, int] | None = None,
) -> str:
    seen = sum(jobs.get(s.value, 0) for s in JobStatus if s != JobStatus.NEW)
    now = datetime.now(tz)
    lines = [
        "📊 <b>Stats</b> (jobs are kept for 60 days)",
        "",
        f"💼 Jobs found: {sum(jobs.values())} · shown to you: {seen}",
        f"⭐ Saved: {jobs.get(JobStatus.SAVED.value, 0)} · ✅ Applied: {jobs.get(JobStatus.APPLIED.value, 0)}"
        f" · 👎 Not relevant: {jobs.get(JobStatus.NOT_RELEVANT.value, 0)}",
        *(
            [f"📌 Applications: {sum(applications.values())} (📧 {applications.get(ApplyMethod.EMAIL.value, 0)} by email"
             f" · 🚀 {applications.get(ApplyMethod.SITE.value, 0)} on the site)"]
            if applications is not None
            else []
        ),
        f"📬 Recruiter mails: {sum(mails.values())} · alerted: {_alerted(mails)}"
        f" · replied: {mails.get(MailStatus.SENT.value, 0)}",
        f"🤖 AI calls today: {ai_calls_today}",
    ]
    times = []
    if last_job_run:
        times.append(f"last job search {format_clock(last_job_run.astimezone(tz), now)}")
    if last_mail_check:
        times.append(f"last mail check {format_clock(last_mail_check.astimezone(tz), now)}")
    if times:
        lines.append("🕒 " + " · ".join(times))
    return "\n".join(lines)
