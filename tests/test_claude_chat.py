"""Tests app/claude_chat.get_reply against a fake Anthropic client — no network call, no
API key needed. Covers what this app controls: history and system prompt passed through,
text extracted from content blocks, usage captured. Does NOT cover whether
`client.messages.create(...)` is the exact right call against the real anthropic-python
1.x async client — that needs a live key to confirm (see PHASE1_TASKS.md M5/M7).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.claude_chat import get_reply


class _FakeTextBlock:
    type = "text"

    def __init__(self, text: str):
        self.text = text


class _FakeMessages:
    def __init__(self, response):
        self._response = response
        self.captured_kwargs: dict | None = None

    async def create(self, **kwargs):
        self.captured_kwargs = kwargs
        return self._response


class _FakeClient:
    def __init__(self, response):
        self.messages = _FakeMessages(response)


def _fake_response(text: str, input_tokens: int, output_tokens: int, stop_reason: str = "end_turn"):
    return SimpleNamespace(
        content=[_FakeTextBlock(text)],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
        stop_reason=stop_reason,
    )


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_get_reply_returns_text_and_usage(monkeypatch):
    fake_client = _FakeClient(_fake_response("Try checking your loop condition.", 50, 20))
    monkeypatch.setattr("app.claude_chat.get_client", lambda: fake_client)

    reply = await get_reply([{"role": "user", "content": "my loop never ends"}])

    assert reply.text == "Try checking your loop condition."
    assert reply.input_tokens == 50
    assert reply.output_tokens == 20
    assert reply.stop_reason == "end_turn"


@pytest.mark.anyio
async def test_get_reply_passes_history_and_model(monkeypatch):
    fake_client = _FakeClient(_fake_response("ok", 1, 1))
    monkeypatch.setattr("app.claude_chat.get_client", lambda: fake_client)

    history = [{"role": "user", "content": "my bug is X"}]
    await get_reply(history)

    assert fake_client.messages.captured_kwargs["messages"] == history
    assert fake_client.messages.captured_kwargs["model"] == "claude-sonnet-5"
    assert "system" in fake_client.messages.captured_kwargs
