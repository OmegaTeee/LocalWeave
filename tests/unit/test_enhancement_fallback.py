"""Unusable model output must never replace the user's message."""

import json
from unittest.mock import AsyncMock

import pytest

from localweave.enhancement.llm_client import (
    ChatCompletionChoice,
    ChatCompletionResponse,
    ChatMessage,
    LLMError,
)
from localweave.enhancement.service import EnhancementService


def _reply(content: str | None, finish_reason: str = "stop") -> ChatCompletionResponse:
    message = ChatMessage(role="assistant", content=content)
    choice = ChatCompletionChoice(
        index=0, message=message, finish_reason=finish_reason
    )
    return ChatCompletionResponse(
        id="x", object="chat.completion", created=0, model="m", choices=[choice]
    )


@pytest.fixture
async def svc(tmp_path):
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps({"default": {"model": "m", "system_prompt": "x"}}))
    service = EnhancementService(rules_path=rules, cache_persistent=False)
    await service._load_rules_async()
    yield service
    await service.close()


@pytest.mark.parametrize(
    "reply",
    [
        _reply(""),
        _reply(None),
        _reply("  \n"),
        _reply("", "length"),
        _reply("Fix the lo", "length"),
    ],
)
async def test_empty_or_cut_off_reply_keeps_original(svc, reply):
    svc._llm.chat_completion = AsyncMock(return_value=reply)
    # More calls than the breaker threshold: the server answered, so the
    # breaker must stay closed, and bad replies must not be cached.
    for _ in range(5):
        result = await svc.enhance("fix login", "c")
        assert result.enhanced == "fix login"
        assert not result.was_enhanced
        assert not result.enhanced_by_llm
        assert not result.cached
        assert result.error

    svc._llm.chat_completion = AsyncMock(return_value=_reply("Fix the login."))
    result = await svc.enhance("fix login", "c")
    assert result.enhanced == "Fix the login."
    assert result.error is None


@pytest.mark.parametrize(
    "outcome", [{"return_value": _reply("")}, {"side_effect": LLMError("down")}]
)
async def test_long_prompt_falls_back_to_full_text(svc, outcome):
    svc._llm.chat_completion = AsyncMock(**outcome)
    prompt = "word " * 6000
    result = await svc.enhance(prompt, "c", shorten_long=True)
    assert result.original == prompt
    assert result.enhanced == prompt
    sent = svc._llm.chat_completion.call_args.kwargs["messages"][-1]["content"]
    assert len(sent) < len(prompt)


async def test_cloud_reply_cut_off_keeps_original(svc):
    svc._rules["default"].privacy_level = "free_ok"
    svc._default_rule = svc._rules["default"]
    svc._llm.chat_completion = AsyncMock(side_effect=LLMError("down"))
    svc._cloud_client = AsyncMock()
    svc._cloud_client.generate_from_prompt = AsyncMock(side_effect=LLMError("cut"))
    prompt = "word " * 6000
    result = await svc.enhance(prompt, "c", shorten_long=True)
    assert result.enhanced == prompt
    sent = svc._cloud_client.generate_from_prompt.call_args.kwargs["prompt"]
    assert len(sent) < len(prompt)


async def test_long_prompt_is_not_rewritten(svc):
    svc._llm.chat_completion = AsyncMock(return_value=_reply("Short rewrite."))
    prompt = "word " * 6000
    result = await svc.enhance(prompt, "c")
    assert result.enhanced == prompt
    assert result.error == "Prompt too long to enhance"
    svc._llm.chat_completion.assert_not_awaited()

    result = await svc.enhance(prompt, "c", shorten_long=True)
    assert result.enhanced == "Short rewrite."
