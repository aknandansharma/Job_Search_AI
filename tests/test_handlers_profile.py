"""Handler behaviour with Telegram and MongoDB replaced by fakes."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import Chat, Document, Message, Update

from app.bot import handlers_profile
from app.services.container import SERVICES_KEY
from tests.conftest import OWNER_CHAT_ID, STRANGER_CHAT_ID
from tests.fakes import make_services


@pytest.fixture
def replies(monkeypatch):
    """Capture every reply_text call instead of talking to Telegram."""
    mock = AsyncMock()
    monkeypatch.setattr(Message, "reply_text", mock)
    return mock


@pytest.fixture
def context():
    services = make_services()
    return SimpleNamespace(application=SimpleNamespace(bot_data={SERVICES_KEY: services}), bot=AsyncMock())


def make_update(text: str | None = None, chat_id: int = OWNER_CHAT_ID, document: Document | None = None) -> Update:
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=chat_id, type=Chat.PRIVATE),
        text=text,
        document=document,
    )
    return Update(update_id=1, message=message)


def last_reply(replies: AsyncMock) -> str:
    return replies.call_args.args[0]


async def test_setexp_then_profile_shows_three_years(replies, context):
    await handlers_profile.set_experience(make_update("/setexp 3"), context)
    await handlers_profile.show_profile(make_update("/profile"), context)
    assert "3 years" in last_reply(replies)


async def test_setrole_parses_comma_list(replies, context):
    await handlers_profile.set_role(make_update("/setrole Full Stack Developer,  Node.js Developer"), context)
    profile = await context.application.bot_data[SERVICES_KEY].profiles.get()
    assert profile.primary_roles == ["Full Stack Developer", "Node.js Developer"]
    assert "Full Stack Developer, Node.js Developer" in last_reply(replies)


async def test_setexp_without_number_shows_usage(replies, context):
    await handlers_profile.set_experience(make_update("/setexp lots"), context)
    assert "Usage" in last_reply(replies)
    assert await context.application.bot_data[SERVICES_KEY].profiles.get() is None


async def test_profile_without_resume_asks_for_pdf(replies, context):
    await handlers_profile.show_profile(make_update("/profile"), context)
    assert "Send me your resume" in last_reply(replies)


async def test_docx_upload_gets_friendly_error_and_no_ai_call(replies, context):
    docx = Document(
        file_id="f1",
        file_unique_id="u1",
        file_name="resume.docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        file_size=20_000,
    )
    await handlers_profile.handle_resume(make_update(document=docx), context)
    assert "PDF" in last_reply(replies)
    context.application.bot_data[SERVICES_KEY].ai.complete_json.assert_not_called()


async def test_stranger_gets_no_reply(replies, context):
    await handlers_profile.start(make_update("/start", chat_id=STRANGER_CHAT_ID), context)
    await handlers_profile.set_experience(make_update("/setexp 5", chat_id=STRANGER_CHAT_ID), context)
    replies.assert_not_called()
    assert await context.application.bot_data[SERVICES_KEY].profiles.get() is None
