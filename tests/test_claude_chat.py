"""Tests the orchestration in app/claude_chat.py against a fake Anthropic client — no
network call, no API key needed. This covers everything *this app* controls: that history
and system prompt are passed through, that streamed text is accumulated correctly, and
that usage is captured after the stream ends.

What this does NOT cover: whether `client.messages.stream(...)`, `.text_stream`, and
`.get_final_message()` are the exact right calls against the real anthropic-python 1.x
async client. That needs a live API key to confirm — see PHASE1_TASKS.md M5.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from app.claude_chat import ReplyAccumulator, stream_reply


@dataclass
class _FakeUsage:
    input_tokens: int
    output_tokens: int


class _FakeStream:
    def __init__(self, chunks: list[str], input_tokens: int, output_tokens: int, stop_reason: str):
        self._chunks = chunks
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._stop_reason = stop_reason

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def _text_stream_gen(self):
        for chunk in self._chunks:
            yield chunk

    @property
    def text_stream(self):
        return self._text_stream_gen()

    async def get_final_message(self):
        return SimpleNamespace(
            usage=_FakeUsage(self._input_tokens, self._output_tokens),
            stop_reason=self._stop_reason,
        )


class _FakeMessages:
    def __init__(self, fake_stream: _FakeStream):
        self._fake_stream = fake_stream
        self.captured_kwargs: dict | None = None

    def stream(self, **kwargs):
        self.captured_kwargs = kwargs
        return self._fake_stream


class _FakeClient:
    def __init__(self, fake_stream: _FakeStream):
        self.messages = _FakeMessages(fake_stream)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_stream_reply_accumulates_text_and_usage(monkeypatch):
    fake_stream = _FakeStream(
        ["Hel", "lo, ", "world!"], input_tokens=42, output_tokens=7, stop_reason="end_turn"
    )
    fake_client = _FakeClient(fake_stream)
    monkeypatch.setattr("app.claude_chat.get_client", lambda: fake_client)

    accumulator = ReplyAccumulator()
    history = [{"role": "user", "content": "hi"}]

    chunks = [chunk async for chunk in stream_reply(history, accumulator)]

    assert chunks == ["Hel", "lo, ", "world!"]
    assert accumulator.text == "Hello, world!"
    assert accumulator.input_tokens == 42
    assert accumulator.output_tokens == 7
    assert accumulator.stop_reason == "end_turn"


@pytest.mark.anyio
async def test_stream_reply_passes_history_and_model(monkeypatch):
    fake_stream = _FakeStream([], input_tokens=1, output_tokens=1, stop_reason="end_turn")
    fake_client = _FakeClient(fake_stream)
    monkeypatch.setattr("app.claude_chat.get_client", lambda: fake_client)

    history = [{"role": "user", "content": "my bug is X"}]
    accumulator = ReplyAccumulator()
    async for _ in stream_reply(history, accumulator):
        pass

    assert fake_client.messages.captured_kwargs["messages"] == history
    assert fake_client.messages.captured_kwargs["model"] == "claude-sonnet-5"
    assert "system" in fake_client.messages.captured_kwargs
