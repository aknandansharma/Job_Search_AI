"""Owner-only access (FR-01): the bot answers one Telegram chat ID and ignores everyone else."""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from telegram import Update
from telegram.ext import ApplicationHandlerStop, ContextTypes

from app.config import get_settings

logger = logging.getLogger(__name__)

HandlerResult = TypeVar("HandlerResult")
Handler = Callable[..., Awaitable[HandlerResult]]


def is_owner(update: object) -> bool:
    if not isinstance(update, Update) or update.effective_chat is None:
        return False
    return update.effective_chat.id == get_settings().allowed_chat_id


def owner_only(func: Handler[HandlerResult]) -> Handler[HandlerResult | None]:
    """Decorator for every handler: silently drop updates from other chats."""

    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args: Any, **kwargs: Any) -> HandlerResult | None:
        if not is_owner(update):
            return None
        return await func(update, context, *args, **kwargs)

    return wrapper


async def block_strangers(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Runs before all other handlers (group -1) and stops any update not from the owner."""
    if is_owner(update):
        return
    chat = update.effective_chat if isinstance(update, Update) else None
    logger.warning("Ignored update from chat %s", chat.id if chat else "unknown")
    raise ApplicationHandlerStop
