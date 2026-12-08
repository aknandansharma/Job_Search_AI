"""One OpenAI-SDK client: OpenAI by default, or any OpenAI-compatible provider set in .env."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TypeVar

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.config import PROMPTS_DIR, Settings
from app.db.repositories import StateRepository

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

MAX_ATTEMPTS = 4
WARN_AT_FRACTION = 0.8
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


class AIError(Exception):
    """Base class for AI failures; `user_message` is safe to show in Telegram."""

    user_message = "The AI request failed. Please try again in a minute."


class AIRateLimitError(AIError):
    user_message = (
        "The AI provider's rate limit was reached. Please wait a minute and try again "
        "(or check the usage limits on your AI account)."
    )


class AIQuotaError(AIError):
    user_message = (
        "Your AI account has run out of credits, so I can't use the AI right now. "
        "Add credits on your AI provider's billing page (OpenAI: platform.openai.com → Settings → Billing), "
        "then try again."
    )


class AIUnavailableError(AIError):
    user_message = "The AI service timed out or is unavailable right now. Please try again shortly."


class AIInvalidJSONError(AIError):
    user_message = (
        "The AI returned an answer I couldn't read. Please try again, or set your profile "
        "by hand with /setrole, /setexp, /setskills and /setlocation."
    )


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def extract_json(text: str) -> str:
    """Strip code fences and any text around the outermost JSON object."""
    text = _FENCE_RE.sub("", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


_QUOTA_CODES = {"insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached"}


def _is_out_of_credits(exc: BaseException) -> bool:
    """A 429 that waiting won't fix: the account has no credits or hit its spending limit."""
    if not isinstance(exc, openai.RateLimitError):
        return False
    return bool({getattr(exc, "code", None), getattr(exc, "type", None)} & _QUOTA_CODES)


def _is_retryable(exc: BaseException) -> bool:
    if _is_out_of_credits(exc):
        return False
    if isinstance(exc, (openai.RateLimitError, openai.APITimeoutError, openai.APIConnectionError)):
        return True
    return isinstance(exc, openai.APIStatusError) and exc.status_code >= 500


class AIClient:
    def __init__(self, settings: Settings, state: StateRepository | None = None) -> None:
        self._client = AsyncOpenAI(
            base_url=settings.ai_base_url,
            api_key=settings.ai_api_key.get_secret_value(),
            timeout=settings.ai_timeout_seconds,
            max_retries=0,  # tenacity handles retries
        )
        self._model = settings.ai_model
        self._daily_limit = settings.ai_daily_limit
        self._tz = settings.tz
        self._state = state
        self._notify: Callable[[str], Awaitable[None]] | None = None
        self._quota_warned_on: str | None = None

    def set_limit_alert(self, notify: Callable[[str], Awaitable[None]]) -> None:
        """Called with a message when today's AI calls reach 80% and 100% of AI_DAILY_LIMIT."""
        self._notify = notify

    async def complete_text(self, system: str, user: str) -> str:
        return await self._chat([{"role": "system", "content": system}, {"role": "user", "content": user}])

    async def complete_json(self, system: str, user: str, schema: type[T]) -> T:
        """Ask for a JSON object, validate it, and ask once for a fix if it is invalid."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        raw = await self._chat(messages, json_mode=True)
        try:
            return schema.model_validate_json(extract_json(raw))
        except ValidationError as first_error:
            logger.warning("AI JSON failed validation (%d errors); asking for a fix", first_error.error_count())
            messages += [
                {"role": "assistant", "content": raw},
                {
                    "role": "user",
                    "content": (
                        "Your reply was not valid JSON for the required format. Errors:\n"
                        f"{first_error}\n\n"
                        "Fix it and return ONLY the corrected JSON object, nothing else."
                    ),
                },
            ]
        raw = await self._chat(messages, json_mode=True)
        try:
            return schema.model_validate_json(extract_json(raw))
        except ValidationError as exc:
            raise AIInvalidJSONError("AI returned invalid JSON twice") from exc

    async def _chat(self, messages: list[dict[str, str]], json_mode: bool = False) -> str:
        extra = {"response_format": {"type": "json_object"}} if json_mode else {}
        try:
            async for attempt in AsyncRetrying(
                retry=retry_if_exception(_is_retryable),
                wait=wait_exponential(multiplier=2, min=2, max=30),
                stop=stop_after_attempt(MAX_ATTEMPTS),
                reraise=True,
            ):
                with attempt:
                    if attempt.retry_state.attempt_number > 1:
                        logger.info("Retrying AI call (attempt %d)", attempt.retry_state.attempt_number)
                    await self._count_call()
                    response = await self._client.chat.completions.create(
                        model=self._model, messages=messages, **extra
                    )
        except openai.RateLimitError as exc:
            if _is_out_of_credits(exc):
                await self._warn_out_of_credits()
                raise AIQuotaError("AI account has no credits left") from exc
            raise AIRateLimitError(str(exc)) from exc
        except (openai.APITimeoutError, openai.APIConnectionError) as exc:
            raise AIUnavailableError(str(exc)) from exc
        except openai.APIStatusError as exc:
            if exc.status_code >= 500:
                raise AIUnavailableError(str(exc)) from exc
            raise AIError(f"AI request rejected with HTTP {exc.status_code}") from exc
        except RetryError as exc:  # pragma: no cover - reraise=True makes this unlikely
            raise AIUnavailableError(str(exc)) from exc

        content = response.choices[0].message.content if response.choices else None
        if not content:
            raise AIInvalidJSONError("AI returned an empty reply") if json_mode else AIError("AI returned an empty reply")
        return content

    async def _warn_out_of_credits(self) -> None:
        """Tell the owner once a day: background tasks (mail checks) would otherwise fail silently."""
        day = datetime.now(self._tz).date().isoformat()
        logger.error("AI account has no credits left; AI features are paused until credits are added")
        if self._notify is None or self._quota_warned_on == day:
            return
        self._quota_warned_on = day
        try:
            await self._notify(f"⚠️ {AIQuotaError.user_message}")
        except Exception:
            logger.warning("Could not send the out-of-credits warning", exc_info=True)

    async def _count_call(self) -> None:
        """Daily request counter, so we can warn before the daily limit is hit."""
        if self._state is None:
            return
        day = datetime.now(self._tz).date().isoformat()
        try:
            count = await self._state.increment_daily("ai_calls", day)
        except Exception:  # the counter must never block an AI call
            logger.warning("Could not update the AI call counter", exc_info=True)
            return
        warn_at = max(1, math.ceil(self._daily_limit * WARN_AT_FRACTION))
        if count >= warn_at:
            logger.warning("AI calls today: %d of a %d/day limit", count, self._daily_limit)
        if self._notify is not None and count in (warn_at, self._daily_limit):  # once each per day
            word = "reached" if count >= self._daily_limit else "at 80% of"
            try:
                await self._notify(
                    f"⚠️ AI calls today: {count}, {word} your AI_DAILY_LIMIT of {self._daily_limit}. "
                    "I keep working; this is only a warning so a loop can't run up your bill unnoticed."
                )
            except Exception:
                logger.warning("Could not send the AI usage warning", exc_info=True)
