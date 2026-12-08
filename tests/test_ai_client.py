from types import SimpleNamespace

import httpx2
import openai
import pytest
from pydantic import BaseModel
from tenacity import wait_none

from app.config import get_settings
from app.services import ai_client as ai_module
from app.services.ai_client import (
    AIClient,
    AIError,
    AIInvalidJSONError,
    AIQuotaError,
    AIRateLimitError,
    AIUnavailableError,
    extract_json,
)


class Answer(BaseModel):
    category: str
    important: bool


def test_extract_json_strips_fences_and_prose():
    assert extract_json('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert extract_json('Sure! Here it is: {"a": 1} Hope that helps.') == '{"a": 1}'
    assert extract_json('{"a": 1}') == '{"a": 1}'


class ScriptedAI(AIClient):
    """AIClient whose network call returns scripted replies."""

    def __init__(self, replies: list[str]) -> None:
        super().__init__(get_settings(), state=None)
        self.replies = list(replies)
        self.sent: list[list[dict[str, str]]] = []

    async def _chat(self, messages, json_mode=False):
        self.sent.append(list(messages))
        return self.replies.pop(0)


async def test_complete_json_valid_on_first_try():
    ai = ScriptedAI(['{"category": "interview", "important": true}'])
    result = await ai.complete_json("sys", "user", Answer)
    assert result == Answer(category="interview", important=True)
    assert len(ai.sent) == 1


async def test_complete_json_asks_once_for_a_fix():
    ai = ScriptedAI(["not json at all", '```json\n{"category": "offer", "important": true}\n```'])
    result = await ai.complete_json("sys", "user", Answer)
    assert result.category == "offer"
    assert len(ai.sent) == 2
    retry_messages = ai.sent[1]
    assert retry_messages[-2] == {"role": "assistant", "content": "not json at all"}
    assert "ONLY the corrected JSON" in retry_messages[-1]["content"]


async def test_complete_json_gives_up_after_second_invalid_reply():
    ai = ScriptedAI(['{"category": 1}', '{"still": "wrong"}'])
    with pytest.raises(AIInvalidJSONError):
        await ai.complete_json("sys", "user", Answer)
    assert len(ai.sent) == 2


# --- Retries around the real OpenAI SDK errors (tenacity) -------------------------------------

_REQUEST = httpx2.Request("POST", "https://example.test/v1/chat/completions")


def _status_error(cls, status: int):
    return cls("error", response=httpx2.Response(status, request=_REQUEST), body=None)


def _reply(content: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class FlakyCreate:
    """Stands in for client.chat.completions.create: raises the given errors, then succeeds."""

    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = 0

    async def __call__(self, **kwargs):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return _reply('{"category": "other", "important": false}')


@pytest.fixture
def ai(monkeypatch):
    monkeypatch.setattr(ai_module, "wait_exponential", lambda **_: wait_none())
    return AIClient(get_settings(), state=None)


def _install(ai, create):
    ai._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


async def test_retries_429_then_succeeds(ai):
    create = FlakyCreate([_status_error(openai.RateLimitError, 429), openai.APITimeoutError(request=_REQUEST)])
    _install(ai, create)
    assert (await ai.complete_json("s", "u", Answer)).category == "other"
    assert create.calls == 3


async def test_rate_limit_that_never_clears_maps_to_friendly_error(ai):
    create = FlakyCreate([_status_error(openai.RateLimitError, 429)] * 4)
    _install(ai, create)
    with pytest.raises(AIRateLimitError):
        await ai.complete_text("s", "u")
    assert create.calls == 4  # section 10.1: 4 attempts


async def test_server_errors_map_to_unavailable(ai):
    _install(ai, FlakyCreate([_status_error(openai.InternalServerError, 503)] * 4))
    with pytest.raises(AIUnavailableError):
        await ai.complete_text("s", "u")


async def test_client_errors_are_not_retried(ai):
    create = FlakyCreate([_status_error(openai.BadRequestError, 400)])
    _install(ai, create)
    with pytest.raises(AIError):
        await ai.complete_text("s", "u")
    assert create.calls == 1


async def test_no_credits_is_not_retried_and_warns_once_a_day(ai):
    out_of_credits = openai.RateLimitError(
        "You have no credits remaining",
        response=httpx2.Response(429, request=_REQUEST),
        body={"code": "credit_balance_exhausted", "type": "insufficient_quota", "message": "no credits"},
    )
    create = FlakyCreate([out_of_credits, out_of_credits])
    _install(ai, create)
    warnings = []

    async def notify(text):
        warnings.append(text)

    ai.set_limit_alert(notify)
    for _ in range(2):
        with pytest.raises(AIQuotaError) as caught:
            await ai.complete_text("s", "u")
    assert create.calls == 2  # one call each time: waiting does not bring credits back
    assert "run out of credits" in caught.value.user_message
    assert len(warnings) == 1 and "Billing" in warnings[0]
