"""Server-side Claude integration. The Anthropic API key never reaches the browser.

Non-streaming: a reply has to pass the safety postcheck (app/moderation.py) before a
student ever sees it, so there's no benefit to streaming tokens live to the browser only
to potentially retract them — see PHASE1_TASKS.md M7 for that trade-off (this replaced
M5's token-streaming approach once M7's safety requirement made it moot).

max_tokens was originally 1024, sized for short debugging snippets — too low once the
webapp artifact feature (M11-ish) started asking for a complete, self-contained HTML
document. A live request for a modest to-do-list app hit max_tokens mid-script (stop_reason
"max_tokens", no closing code fence), so the artifact panel silently got nothing even
though a real reply was generated and billed. Raised to 4096, confirmed against the real
API that this comfortably finishes a small-to-medium web app and still returns well short
of the SDK's non-streaming timeout guard (stop_reason "end_turn", not a timeout/stream
error).
"""

from __future__ import annotations

from dataclasses import dataclass

import anthropic

from app.config import get_settings
from app.system_prompt import SYSTEM_PROMPT

MODEL = "claude-sonnet-5"
MAX_RESPONSE_TOKENS = 4096

_client: anthropic.AsyncAnthropic | None = None


def get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=get_settings().anthropic_api_key)
    return _client


@dataclass
class ChatReply:
    text: str
    input_tokens: int
    output_tokens: int
    stop_reason: str


async def get_reply(history: list[dict]) -> ChatReply:
    client = get_client()
    response = await client.messages.create(
        model=MODEL,
        max_tokens=MAX_RESPONSE_TOKENS,
        system=SYSTEM_PROMPT,
        messages=history,
    )
    text = "".join(block.text for block in response.content if block.type == "text")
    return ChatReply(
        text=text,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        stop_reason=response.stop_reason,
    )
