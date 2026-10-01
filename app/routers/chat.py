"""The actual chat surface (M5). Conversation persistence, the message send/receive
flow, and streaming to the browser.

Moderation (M7) is NOT wired in yet — messages go to and from Claude unfiltered. Do not
point a real student at this until M7 lands and the Phase 0 gate in PHASE1_TASKS.md is
closed.
"""

from __future__ import annotations

import datetime
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from app.claude_chat import ReplyAccumulator, stream_reply
from app.db import tenant_connection
from app.dependencies import CurrentTeam, require_team
from app.killswitch import assert_action_allowed
from app.pricing import sonnet_5_cost_micros
from app.templates import templates

router = APIRouter()

BUDGET_EXHAUSTED_MESSAGE = (
    "Your team has used its AI budget for today. Ask your instructor if you need more."
)
SAFETY_CAP_MESSAGE = "This program has reached its usage limit for now. Ask your instructor for help."


async def _get_or_create_conversation(conn, cohort_id: str, team_id: str):
    today = datetime.date.today().isoformat()

    row = await (
        await conn.execute(
            "SELECT id, session_token_budget, tokens_used FROM conversations "
            "WHERE cohort_id = %s AND team_id = %s AND session_label = %s",
            (cohort_id, team_id, today),
        )
    ).fetchone()
    if row is not None:
        return row

    team_row = await (
        await conn.execute("SELECT session_token_budget FROM teams WHERE id = %s", (team_id,))
    ).fetchone()
    default_budget = team_row[0]

    inserted = await (
        await conn.execute(
            "INSERT INTO conversations (cohort_id, team_id, session_label, session_token_budget) "
            "VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (cohort_id, team_id, session_label) DO NOTHING "
            "RETURNING id, session_token_budget, tokens_used",
            (cohort_id, team_id, today, default_budget),
        )
    ).fetchone()
    if inserted is not None:
        return inserted

    # Lost a create-race to a concurrent request for the same team+day — read what it made.
    return await (
        await conn.execute(
            "SELECT id, session_token_budget, tokens_used FROM conversations "
            "WHERE cohort_id = %s AND team_id = %s AND session_label = %s",
            (cohort_id, team_id, today),
        )
    ).fetchone()


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request, team: CurrentTeam = Depends(require_team)):
    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        conv_id, session_token_budget, tokens_used = await _get_or_create_conversation(
            conn, team.cohort_id, team.team_id
        )

        messages = await (
            await conn.execute(
                "SELECT role, content FROM messages WHERE conversation_id = %s ORDER BY created_at",
                (conv_id,),
            )
        ).fetchall()

        any_other_conversation = await (
            await conn.execute(
                "SELECT 1 FROM conversations WHERE cohort_id = %s AND team_id = %s "
                "AND id != %s LIMIT 1",
                (team.cohort_id, team.team_id, conv_id),
            )
        ).fetchone()

    return templates.TemplateResponse(
        request,
        "chat.html",
        {
            "team_code": team.team_code,
            "messages": messages,
            "tokens_used": tokens_used,
            "session_token_budget": session_token_budget,
            "is_first_session": any_other_conversation is None,
        },
    )


@router.post("/chat/send")
async def send_message(message: str = Form(...), team: CurrentTeam = Depends(require_team)):
    assert_action_allowed("send_message")

    message = message.strip()
    if not message:
        return StreamingResponse(iter([b""]), media_type="text/plain")

    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        conv_id, session_token_budget, tokens_used = await _get_or_create_conversation(
            conn, team.cohort_id, team.team_id
        )

        spent_micros, budget_cap_micros = await (
            await conn.execute(
                "SELECT spent_micros, budget_cap_micros FROM teams WHERE id = %s",
                (team.team_id,),
            )
        ).fetchone()

        if spent_micros >= budget_cap_micros:
            return StreamingResponse(
                iter([SAFETY_CAP_MESSAGE.encode()]), media_type="text/plain", status_code=429
            )
        if tokens_used >= session_token_budget:
            return StreamingResponse(
                iter([BUDGET_EXHAUSTED_MESSAGE.encode()]), media_type="text/plain", status_code=429
            )

        await conn.execute(
            "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content) "
            "VALUES (%s, %s, %s, 'user', %s)",
            (conv_id, team.cohort_id, team.team_id, message),
        )

        rows = await (
            await conn.execute(
                "SELECT role, content FROM messages WHERE conversation_id = %s ORDER BY created_at",
                (conv_id,),
            )
        ).fetchall()

    history = [{"role": role, "content": content} for role, content in rows]
    accumulator = ReplyAccumulator()

    async def body() -> AsyncIterator[bytes]:
        async for chunk in stream_reply(history, accumulator):
            yield chunk.encode("utf-8")

        cost_micros = sonnet_5_cost_micros(accumulator.input_tokens, accumulator.output_tokens)
        total_tokens = accumulator.input_tokens + accumulator.output_tokens

        async with tenant_connection(team.cohort_id, team.team_id) as conn2:
            msg_row = await (
                await conn2.execute(
                    "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content, "
                    "input_tokens, output_tokens) VALUES (%s, %s, %s, 'assistant', %s, %s, %s) "
                    "RETURNING id",
                    (
                        conv_id,
                        team.cohort_id,
                        team.team_id,
                        accumulator.text,
                        accumulator.input_tokens,
                        accumulator.output_tokens,
                    ),
                )
            ).fetchone()
            await conn2.execute(
                "UPDATE conversations SET tokens_used = tokens_used + %s WHERE id = %s",
                (total_tokens, conv_id),
            )
            await conn2.execute(
                "UPDATE teams SET spent_micros = spent_micros + %s WHERE id = %s",
                (cost_micros, team.team_id),
            )
            await conn2.execute(
                "INSERT INTO usage_ledger (cohort_id, team_id, message_id, cost_micros) "
                "VALUES (%s, %s, %s, %s)",
                (team.cohort_id, team.team_id, msg_row[0], cost_micros),
            )

    return StreamingResponse(body(), media_type="text/plain")
