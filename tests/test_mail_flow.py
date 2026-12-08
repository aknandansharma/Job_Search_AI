"""Phases 4-5: inbox check, alerts, reply drafts, and the rule that nothing is sent without a Send tap (FR-20)."""

from __future__ import annotations

import dataclasses
import smtplib
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import CallbackQuery, Chat, Message, Update, User

from app.bot import delivery, handlers_mail
from app.models.mail import MailCategory, MailClassification, MailStatus
from app.scheduler import jobs as scheduler
from app.services import mail_sender
from app.services.ai_client import AIQuotaError, AIUnavailableError
from app.services.container import SERVICES_KEY
from app.services.mail_reader import FetchResult, MailAuthError
from app.services.mail_sender import MailSender, SendNotApprovedError, build_reply
from app.services.mail_watcher import LAST_UID_KEY, UIDVALIDITY_KEY, MailWatcher
from app.services.reply_drafter import clean_draft, draft_request, find_placeholders
from tests.conftest import OWNER_CHAT_ID
from tests.fakes import FakeDB, make_incoming, make_profile, make_services, make_stored_mail

NOW = datetime.now(UTC)
GOOD_DRAFT = "Hi Priya,\n\nThank you. I am free on Thursday or Friday after 6 pm.\n\nRegards,\nTest User"


@pytest.fixture(autouse=True)
def no_send_gap(monkeypatch):
    monkeypatch.setattr(delivery, "SEND_GAP_SECONDS", 0)


class FakeReader:
    def __init__(self, mails):
        self.mails = mails
        self.calls: list[tuple] = []

    async def fetch_new(self, last_uid, uidvalidity):
        self.calls.append((last_uid, uidvalidity))
        return FetchResult(list(self.mails), 7, max((m.uid for m in self.mails), default=last_uid or 0))

    async def fetch_one(self, uid, uidvalidity, message_id):
        return next((m for m in self.mails if m.message_id == message_id), None)


def verdict(important=True, category=MailCategory.INTERVIEW):
    return MailClassification(category=category, summary="Wants slots this week.", needs_reply=important,
                              important=important)


def gmail_services(mails=(), **extra):
    """Services with Gmail configured, a fake reader and a fake AI."""
    db = FakeDB()
    services = make_services(db)
    settings = services.settings.model_copy(update={"gmail_address": "me@gmail.com"})
    reader = FakeReader(list(mails))
    watcher = MailWatcher(reader, services.mails, services.state, services.ai, "me@gmail.com")
    fields = {"settings": settings, "mail_reader": reader, "mail_watcher": watcher, **extra}
    return dataclasses.replace(services, **fields)


# ------------------------------------------------------------------ the watcher (Phase 4)


async def test_check_filters_classifies_stores_and_never_repeats():
    newsletter = make_incoming(uid=1, message_id="<n@x>", is_bulk=True, subject="Jobs digest")
    invite = make_incoming(uid=2, message_id="<i@x>")
    cold = make_incoming(uid=3, message_id="<c@x>", subject="Webinar: hiring trends")
    services = gmail_services([newsletter, invite, cold])
    services.ai.complete_json = AsyncMock(side_effect=[verdict(True), verdict(False, MailCategory.OTHER)])

    alerts = await services.mail_watcher.check(make_profile())
    assert [m.message_id for m in alerts] == ["<i@x>"]
    assert services.ai.complete_json.await_count == 2  # the newsletter never reached the AI
    assert (await services.mails.get(cold.key)).status == MailStatus.SKIPPED
    stored = await services.mails.get(invite.key)
    assert stored.status == MailStatus.ALERTED and stored.summary == "Wants slots this week."
    assert not hasattr(stored, "body")  # the mail body is never stored
    assert await services.state.get(LAST_UID_KEY) == 3 and await services.state.get(UIDVALIDITY_KEY) == 7

    assert await services.mail_watcher.check(make_profile()) == []  # same mails again: no repeats
    assert services.ai.complete_json.await_count == 2


async def test_ai_failure_still_alerts():
    services = gmail_services([make_incoming()])
    services.ai.complete_json = AsyncMock(side_effect=AIUnavailableError("down"))
    (alert,) = await services.mail_watcher.check(None)
    assert alert.important and "AI was unavailable" in alert.summary


async def test_no_ai_credits_holds_mail_until_credits_return():
    invite = make_incoming(uid=1, message_id="<i@x>", subject="Interview invitation - SDE")
    vague = make_incoming(uid=2, message_id="<v@x>", subject="Regarding your profile",
                          body="We have an opening for a Node.js developer. Are you interested?")
    services = gmail_services([invite, vague])
    services.ai.complete_json = AsyncMock(side_effect=AIQuotaError("no credits"))

    alerts = await services.mail_watcher.check(make_profile())
    assert [m.message_id for m in alerts] == ["<i@x>"]  # a clear interview invite still reaches you
    assert "out of credits" in alerts[0].summary
    assert services.ai.complete_json.await_count == 1  # not asked again in the same check
    assert (await services.mails.get(vague.key)).status == MailStatus.PENDING

    services.ai.complete_json = AsyncMock(return_value=verdict(True, MailCategory.OTHER))
    alerts = await services.mail_watcher.check(make_profile())  # credits are back
    assert [m.message_id for m in alerts] == ["<v@x>"]
    held = await services.mails.get(vague.key)
    assert held.status == MailStatus.ALERTED and held.summary == "Wants slots this week."
    assert services.ai.complete_json.await_count == 1  # the alerted invite is not sorted twice


# ------------------------------------------------------------------ the scheduled task


def task_context(services):
    return SimpleNamespace(application=SimpleNamespace(bot_data={SERVICES_KEY: services}), bot=AsyncMock(),
                           job_queue=SimpleNamespace(get_jobs_by_name=lambda name: (), run_once=lambda *a, **k: None))


async def test_mail_task_sends_alert_with_buttons(monkeypatch):
    monkeypatch.setattr(scheduler, "local_now", lambda tz: datetime(2026, 12, 8, 14, tzinfo=tz))
    services = gmail_services([make_incoming()])
    services.ai.complete_json = AsyncMock(return_value=verdict())
    context = task_context(services)
    await scheduler.mail_check_task(context)
    call = context.bot.send_message.await_args.kwargs
    assert call["text"].startswith("🗓 <b>Interview</b> · Priya Sharma (priya@acme.com)")
    assert "↩️ reply needed" in call["text"]
    buttons = call["reply_markup"].inline_keyboard[0]
    assert [b.text for b in buttons] == ["✍️ Draft reply", "🙈 Ignore"]
    assert all(len(b.callback_data.encode()) <= 64 for b in buttons)
    assert call["disable_notification"] is False


async def test_mail_task_is_silent_at_night_and_off_when_disabled(monkeypatch):
    monkeypatch.setattr(scheduler, "local_now", lambda tz: datetime(2026, 12, 8, 2, tzinfo=tz))
    services = gmail_services([make_incoming()])
    services.ai.complete_json = AsyncMock(return_value=verdict())
    context = task_context(services)
    await scheduler.mail_check_task(context)
    assert context.bot.send_message.await_args.kwargs["disable_notification"] is True

    await services.profiles.set_mail_enabled(OWNER_CHAT_ID, False)
    services.mail_watcher.check = AsyncMock()
    await scheduler.mail_check_task(context)
    services.mail_watcher.check.assert_not_called()


async def test_wrong_gmail_password_is_reported_once():
    services = gmail_services()
    services.mail_watcher.check = AsyncMock(side_effect=MailAuthError("Gmail rejected the login"))
    context = task_context(services)
    await scheduler.mail_check_task(context)
    await scheduler.mail_check_task(context)
    assert context.bot.send_message.await_count == 1
    assert "Gmail rejected my login" in context.bot.send_message.await_args.kwargs["text"]


# ------------------------------------------------------------------ sending (Phase 5)


def test_reply_keeps_the_gmail_thread():
    mail = make_stored_mail(reply_to="jobs@acme.com", references="<a@x>")
    message = build_reply(mail, GOOD_DRAFT, "me@gmail.com", "Test User")
    assert message["To"] == "jobs@acme.com"
    assert message["From"] == "Test User <me@gmail.com>"
    assert message["Subject"] == "Re: Interview invitation - Full Stack Developer"
    assert message["In-Reply-To"] == "<m1@acme.com>"
    assert message["References"] == "<a@x> <m1@acme.com>"
    assert build_reply(make_stored_mail(subject="RE: hello"), "x", "me@gmail.com")["Subject"] == "RE: hello"


class FakeSMTP:
    sent: list = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        self.user = user

    def send_message(self, message):
        FakeSMTP.sent.append(message)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(mail_sender.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


@pytest.mark.parametrize("approval", [False, None, 1, "yes"])
async def test_send_refuses_without_explicit_approval(smtp, approval):
    sender = MailSender("me@gmail.com", "app-password")
    with pytest.raises(SendNotApprovedError):
        await sender.send(build_reply(make_stored_mail(), GOOD_DRAFT, "me@gmail.com"), approved_by_user=approval)
    assert smtp.sent == []


async def test_send_with_approval_uses_smtp(smtp):
    await MailSender("me@gmail.com", "app-password").send(
        build_reply(make_stored_mail(), GOOD_DRAFT, "me@gmail.com"), approved_by_user=True
    )
    assert len(smtp.sent) == 1


def test_draft_cleaning_and_placeholders():
    assert clean_draft("```\nSubject: Re: x\n\nHi,\n\n\n\nThanks\n```") == "Hi,\n\nThanks"
    assert find_placeholders("Free at [your slots], notice [your notice period] and [your slots].") == [
        "[your slots]",
        "[your notice period]",
    ]
    assert find_placeholders(GOOD_DRAFT) == []


def test_draft_request_includes_edit_instructions():
    text = draft_request(make_stored_mail(), "Mail body", make_profile(), "make it shorter", "Old draft")
    assert "Name: Test User" in text and "Mail body" in text
    assert "PREVIOUS DRAFT" in text and "Old draft" in text
    assert text.index("make it shorter") > text.index("CHANGES THE CANDIDATE ASKED FOR")
    assert "(Full text unavailable" in draft_request(make_stored_mail(), None, None)


# ------------------------------------------------------------------ the buttons


def button(data: str) -> Update:
    message = Message(message_id=7, date=NOW, chat=Chat(id=OWNER_CHAT_ID, type=Chat.PRIVATE), text="x")
    query = CallbackQuery(id="q", from_user=User(id=OWNER_CHAT_ID, first_name="T", is_bot=False),
                          chat_instance="c", data=data, message=message)
    return Update(update_id=1, callback_query=query)


def text_message(text: str) -> Update:
    message = Message(message_id=8, date=NOW, chat=Chat(id=OWNER_CHAT_ID, type=Chat.PRIVATE), text=text)
    return Update(update_id=2, message=message)


@pytest.fixture
def telegram(monkeypatch):
    calls = SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock(), edit_markup=AsyncMock(), reply=AsyncMock())
    monkeypatch.setattr(CallbackQuery, "answer", calls.answer)
    monkeypatch.setattr(CallbackQuery, "edit_message_text", calls.edit_text)
    monkeypatch.setattr(CallbackQuery, "edit_message_reply_markup", calls.edit_markup)
    monkeypatch.setattr(Message, "reply_text", calls.reply)
    return calls


def handler_context(services):
    progress = SimpleNamespace(message_id=55, edit_text=AsyncMock())
    bot = AsyncMock()
    bot.send_message.return_value = progress
    return SimpleNamespace(application=SimpleNamespace(bot_data={SERVICES_KEY: services}), bot=bot,
                           chat_data={}, args=[], job_queue=SimpleNamespace(get_jobs_by_name=lambda n: (),
                                                                            run_once=MagicMock())), progress


async def stored(services, **overrides):
    mail = make_stored_mail(**overrides)
    await services.mails.insert(mail)
    return mail


async def test_full_flow_draft_edit_send(telegram, smtp):
    sender = MailSender("me@gmail.com", "app-password")
    services = gmail_services([make_incoming()], mail_sender=sender)
    await services.profiles.set_roles(OWNER_CHAT_ID, ["Full Stack Developer"])
    mail = await stored(services)
    context, progress = handler_context(services)

    # Draft reply: the AI writes a draft with a placeholder.
    services.ai.complete_text = AsyncMock(return_value="Hi Priya,\n\nI am free at [your available slots].\n\nRegards,")
    await handlers_mail.draft_button(button(f"mail:d:{mail.key}"), context)
    text = progress.edit_text.await_args.args[0]
    assert "version 1" in text and "Fill these in before sending: [your available slots]" in text
    keyboard = progress.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0]
    assert [b.text for b in keyboard] == ["✅ Send", "✏️ Edit", "❌ Cancel"]
    assert keyboard[0].callback_data == f"mail:s:{mail.key}:1"

    # Send is refused while a [placeholder] is left in.
    await handlers_mail.send_button(button(f"mail:s:{mail.key}:1"), context)
    assert "Fill in [your available slots] first" in telegram.answer.await_args.args[0]
    assert smtp.sent == []

    # Edit: the AI redrafts with the owner's instructions; version 2 replaces version 1.
    assert await handlers_mail.edit_button(button(f"mail:e:{mail.key}"), context) == handlers_mail.EDITING
    services.ai.complete_text = AsyncMock(return_value=GOOD_DRAFT)
    await handlers_mail.edit_instructions(text_message("say I'm free Thu/Fri after 6 pm"), context)
    request = services.ai.complete_text.await_args.args[1]
    assert "say I'm free Thu/Fri after 6 pm" in request and "[your available slots]" in request
    assert (await services.mails.get(mail.key)).draft_version == 2

    # The old version's Send button no longer works.
    await handlers_mail.send_button(button(f"mail:s:{mail.key}:1"), context)
    assert "replaced or cancelled" in telegram.answer.await_args.args[0]
    assert smtp.sent == []

    # Send on the latest draft: sent once, in the same thread.
    await handlers_mail.send_button(button(f"mail:s:{mail.key}:2"), context)
    assert len(smtp.sent) == 1
    assert smtp.sent[0]["In-Reply-To"] == "<m1@acme.com>"
    assert smtp.sent[0].get_content().strip() == GOOD_DRAFT
    after = await services.mails.get(mail.key)
    assert after.status == MailStatus.SENT and after.sent_at is not None
    assert "✅ <b>Sent</b>" in telegram.edit_text.await_args.args[0]

    # A second tap does not send again.
    await handlers_mail.send_button(button(f"mail:s:{mail.key}:2"), context)
    assert telegram.answer.await_args.args[0] == "Already sent ✅"
    assert len(smtp.sent) == 1


async def test_cancel_sends_nothing(telegram, smtp):
    services = gmail_services(mail_sender=MailSender("me@gmail.com", "pw"))
    mail = await stored(services)
    await services.mails.save_draft(mail.key, GOOD_DRAFT)
    context, _ = handler_context(services)
    await handlers_mail.cancel_button(button(f"mail:c:{mail.key}"), context)
    assert "Nothing was sent" in telegram.edit_text.await_args.args[0]
    after = await services.mails.get(mail.key)
    assert after.status == MailStatus.ALERTED and after.draft == ""
    await handlers_mail.send_button(button(f"mail:s:{mail.key}:1"), context)
    assert smtp.sent == []


async def test_failed_send_can_be_retried(telegram, monkeypatch):
    class BrokenSMTP(FakeSMTP):
        def login(self, user, password):
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    monkeypatch.setattr(mail_sender.smtplib, "SMTP_SSL", BrokenSMTP)
    services = gmail_services(mail_sender=MailSender("me@gmail.com", "pw"))
    mail = await stored(services)
    await services.mails.save_draft(mail.key, GOOD_DRAFT)
    context, _ = handler_context(services)
    await handlers_mail.send_button(button(f"mail:s:{mail.key}:1"), context)
    assert "Gmail did not accept the reply" in context.bot.send_message.await_args.kwargs["text"]
    assert (await services.mails.get(mail.key)).status == MailStatus.DRAFTED  # Send works again


async def test_ignore_keeps_only_the_draft_button(telegram):
    services = gmail_services()
    mail = await stored(services)
    context, _ = handler_context(services)
    await handlers_mail.ignore_button(button(f"mail:i:{mail.key}"), context)
    assert (await services.mails.get(mail.key)).status == MailStatus.IGNORED
    keyboard = telegram.edit_markup.await_args.kwargs["reply_markup"].inline_keyboard
    assert [b.text for row in keyboard for b in row] == ["✍️ Draft reply"]


async def test_edit_cancel_and_stale_edit(telegram):
    services = gmail_services()
    mail = await stored(services)
    context, _ = handler_context(services)
    assert await handlers_mail.edit_button(button(f"mail:e:{mail.key}"), context) == handlers_mail.ConversationHandler.END
    await services.mails.save_draft(mail.key, GOOD_DRAFT)
    await handlers_mail.edit_button(button(f"mail:e:{mail.key}"), context)
    assert await handlers_mail.edit_cancel(text_message("/cancel"), context) == handlers_mail.ConversationHandler.END
    assert handlers_mail.EDIT_KEY not in context.chat_data


# ------------------------------------------------------------------ /mail and /stats


async def test_mail_command_without_gmail_explains_setup(telegram):
    context, _ = handler_context(make_services())
    await handlers_mail.mail_command(text_message("/mail"), context)
    assert "Gmail isn't set up yet" in telegram.reply.await_args.args[0]


async def test_mail_on_off(telegram):
    services = gmail_services()
    context, _ = handler_context(services)
    context.args = ["off"]
    await handlers_mail.mail_command(text_message("/mail off"), context)
    assert (await services.profiles.get()).mail_enabled is False
    assert "now <b>off</b>" in telegram.reply.await_args.args[0]
    context.args = ["on"]
    await handlers_mail.mail_command(text_message("/mail on"), context)
    assert "now <b>on</b> for me@gmail.com" in telegram.reply.await_args.args[0]
    context.job_queue.run_once.assert_called_once()


async def test_stats(telegram):
    services = gmail_services()
    await stored(services, message_id="<a@x>")
    await stored(services, message_id="<b@x>", status=MailStatus.SKIPPED)
    sent = await stored(services, message_id="<c@x>")
    await services.mails.save_draft(sent.key, GOOD_DRAFT)
    await services.mails.claim_for_sending(sent.key, 1)
    await services.mails.mark_sent(sent.key)
    context, _ = handler_context(services)
    await handlers_mail.stats_command(text_message("/stats"), context)
    text = telegram.reply.await_args.args[0]
    assert "Recruiter mails: 3 · alerted: 2 · replied: 1" in text
    assert "Jobs found: 0" in text and "AI calls today: 0" in text
