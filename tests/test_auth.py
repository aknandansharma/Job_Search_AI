from datetime import UTC, datetime

import pytest
from telegram import Chat, Message, Update
from telegram.ext import ApplicationHandlerStop

from app.bot.auth import block_strangers, is_owner, owner_only
from tests.conftest import OWNER_CHAT_ID, STRANGER_CHAT_ID


def make_update(chat_id: int, text: str = "/start") -> Update:
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=chat_id, type=Chat.PRIVATE),
        text=text,
    )
    return Update(update_id=1, message=message)


def test_is_owner():
    assert is_owner(make_update(OWNER_CHAT_ID))
    assert not is_owner(make_update(STRANGER_CHAT_ID))
    assert not is_owner(object())


async def test_owner_only_runs_handler_for_owner_and_skips_strangers():
    calls: list[int] = []

    @owner_only
    async def handler(update, context):
        calls.append(update.effective_chat.id)
        return "ran"

    assert await handler(make_update(OWNER_CHAT_ID), None) == "ran"
    assert await handler(make_update(STRANGER_CHAT_ID), None) is None
    assert calls == [OWNER_CHAT_ID]


async def test_block_strangers_stops_other_chats():
    await block_strangers(make_update(OWNER_CHAT_ID), None)  # no exception
    with pytest.raises(ApplicationHandlerStop):
        await block_strangers(make_update(STRANGER_CHAT_ID), None)
