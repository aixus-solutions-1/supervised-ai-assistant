"""Server-side Claude integration. The Anthropic API key never reaches the browser —
every call here runs on the server, per the cockpit's "server-side system prompts, never
sent to the client" discipline (COCKPIT-REVIEW.md §2), extended to the API key itself.

stream_reply() takes a ReplyAccumulator the caller owns so token usage is available after
streaming finishes without needing StopAsyncIteration tricks — and so this orchestration
(what gets sent, what gets recorded) can be unit-tested against a fake Anthropic client,
independent of the one thing that actually needs a live API key: confirming the exact
anthropic-python 1.x async streaming call shape used below. See tests/test_claude_chat.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import anthropic

from app.config import get_settings
from app.system_prompt import SYSTEM_PROMPT

MODEL = "claude-sonnet-5"
MAX_RESPONSE_TOKENS = 1024

_client: anthropic.AsyncAnthropic | None = None


def get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=get_settings().anthropic_api_key)
    return _client


@dataclass
class ReplyAccumulator:
    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str | None = None
    history: list[dict] = field(default_factory=list)


async def stream_reply(history: list[dict], accumulator: ReplyAccumulator) -> AsyncIterator[str]:
    """Yields response text chunks as they arrive; fills `accumulator` with the final
    usage once the stream is exhausted. `history` is the full prior conversation plus the
    new user turn, in Anthropic message-param shape ({"role": ..., "content": ...}).
    """
    client = get_client()
    async with client.messages.stream(
        model=MODEL,
        max_tokens=MAX_RESPONSE_TOKENS,
        system=SYSTEM_PROMPT,
        messages=history,
    ) as stream:
        async for text in stream.text_stream:
            accumulator.text += text
            yield text
        final_message = await stream.get_final_message()
        accumulator.input_tokens = final_message.usage.input_tokens
        accumulator.output_tokens = final_message.usage.output_tokens
        accumulator.stop_reason = final_message.stop_reason
