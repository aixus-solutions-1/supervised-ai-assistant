"""The chat surface. Conversation persistence, the message send/receive flow, and the
safety + prompting-coach pipeline (M7):

  budget check -> precheck (Haiku: safety category + coaching) -> store user message
  -> main reply (Sonnet) -> postcheck (Haiku: safety category) -> store assistant message
  -> respond

Every real token spent — precheck, main reply, postcheck — is folded into the same
budget meter the student sees, so "tokens used" stays honest about what the system
actually costs, not just the visible half of it.

A team can have several named chat threads (see app/conversations.py and
migrations/0010_multiple_conversations.sql) — the budget check/increment always targets
today's *shared* team_daily_budgets row, regardless of which thread a message is posted
to, so starting a new chat for a different topic never buys more total AI spend.
"""

from __future__ import annotations

import base64
import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.artifacts import extract_artifacts, strip_artifacts_for_display
from app.claude_chat import get_reply
from app.conversations import (
    create_conversation,
    get_conversation_owned_by_team,
    get_default_conversation_id,
    get_or_create_daily_budget,
    list_conversations,
    rename_conversation,
)
from app.db import tenant_connection
from app.dependencies import CurrentTeam, require_team
from app.killswitch import assert_action_allowed
from app.moderation import precheck_user_message, postcheck_assistant_reply
from app.notifications import notify_escalation
from app.pricing import haiku_4_5_cost_micros, sonnet_5_cost_micros
from app.storage import download_bytes
from app.templates import templates

router = APIRouter()

BUDGET_EXHAUSTED_MESSAGE = (
    "Your team has used its AI budget for today. Ask your instructor if you need more."
)
SAFETY_CAP_MESSAGE = "This program has reached its usage limit for now. Ask your instructor for help."
BLOCKED_REPLY_MESSAGE = "Let's try that question a different way — ask your instructor if you'd like help."
TOO_FAST_MESSAGE = "Hold on a moment before sending another message."
TALK_TO_CLAUDE_FAILED_MESSAGE = "Couldn't reach the AI just now — try again in a moment."

# Graduated budget warning — a plain number display plus a hard stop at 100% doesn't give
# a team any notice before they're cut off mid-task. Below this, the UI shows nothing extra.
WARNING_THRESHOLD = 0.75

# M10 hardening: a minimum gap between sends, independent of the token budget. The budget
# bounds total spend; this bounds request *frequency* — protecting against a burst of
# rapid-fire requests (a scripted client, or just a kid mashing the button) that could
# still fit under budget while hammering the server and the Anthropic API.
MIN_SECONDS_BETWEEN_MESSAGES = 2


def _budget_status(tokens_used: int, session_token_budget: int) -> str:
    if session_token_budget <= 0 or tokens_used >= session_token_budget:
        return "exhausted"
    if tokens_used / session_token_budget >= WARNING_THRESHOLD:
        return "warning"
    return "ok"


@router.get("/chat")
async def chat_redirect(team: CurrentTeam = Depends(require_team)):
    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        conv_id = await get_default_conversation_id(conn, team.cohort_id, team.team_id)
    return RedirectResponse(url=f"/chat/{conv_id}", status_code=303)


@router.post("/chat/new")
async def new_chat(title: str = Form(""), team: CurrentTeam = Depends(require_team)):
    assert_action_allowed("send_message")
    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        conv_id = await create_conversation(conn, team.cohort_id, team.team_id, title.strip() or None)
    return RedirectResponse(url=f"/chat/{conv_id}", status_code=303)


@router.post("/chat/{conversation_id}/rename")
async def rename_chat(
    conversation_id: str, title: str = Form(""), team: CurrentTeam = Depends(require_team)
):
    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        updated = await rename_conversation(
            conn, team.cohort_id, team.team_id, conversation_id, title.strip() or None
        )
        if not updated:
            raise HTTPException(status_code=404, detail="No such chat")
    return RedirectResponse(url=f"/chat/{conversation_id}", status_code=303)


@router.get("/chat/{conversation_id}", response_class=HTMLResponse)
async def chat_page(request: Request, conversation_id: str, team: CurrentTeam = Depends(require_team)):
    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        conversation = await get_conversation_owned_by_team(
            conn, team.cohort_id, team.team_id, conversation_id
        )
        if conversation is None:
            raise HTTPException(status_code=404, detail="No such chat")

        _, session_token_budget, tokens_used = await get_or_create_daily_budget(
            conn, team.cohort_id, team.team_id
        )

        messages = await (
            await conn.execute(
                "SELECT role, content, coaching_tip, coaching_example_rewrite "
                "FROM messages WHERE conversation_id = %s ORDER BY created_at",
                (conversation_id,),
            )
        ).fetchall()

        conversations = await list_conversations(conn, team.cohort_id, team.team_id)

        uploaded_images = await (
            await conn.execute(
                "SELECT id, filename FROM team_files WHERE cohort_id = %s AND team_id = %s "
                "AND kind = 'image' ORDER BY created_at DESC",
                (team.cohort_id, team.team_id),
            )
        ).fetchall()

        any_message_ever = await (
            await conn.execute(
                "SELECT 1 FROM messages WHERE cohort_id = %s AND team_id = %s LIMIT 1",
                (team.cohort_id, team.team_id),
            )
        ).fetchone()

    # Artifacts are never stored separately — they're derived from each message's full
    # stored text on every render, so there's nothing to keep in sync (see app/artifacts.py).
    display_messages = []
    message_artifacts = []
    for role, content, coaching_tip, coaching_example_rewrite in messages:
        display_messages.append(
            {
                "role": role,
                "content": strip_artifacts_for_display(content),
                "coaching_tip": coaching_tip,
                "coaching_example_rewrite": coaching_example_rewrite,
            }
        )
        message_artifacts.append(extract_artifacts(content))

    # Newest message's artifacts first, but within one message, kept in the order Claude
    # wrote them — matches the live-append JS, which prepends a new message's artifacts
    # as a group without reordering them relative to each other.
    panel_artifacts = []
    for artifacts_for_message in reversed(message_artifacts):
        panel_artifacts.extend(artifacts_for_message)

    return templates.TemplateResponse(
        request,
        "chat.html",
        {
            "team_code": team.team_code,
            "conversation_id": conversation_id,
            "conversation_title": conversation[1],
            "conversations": [
                {"id": c[0], "title": c[1], "is_current": str(c[0]) == conversation_id}
                for c in conversations
            ],
            "messages": display_messages,
            "uploaded_images": [{"id": row[0], "filename": row[1]} for row in uploaded_images],
            "artifacts": panel_artifacts,
            "tokens_used": tokens_used,
            "session_token_budget": session_token_budget,
            "budget_status": _budget_status(tokens_used, session_token_budget),
            "is_first_session": any_message_ever is None,
        },
    )


@router.post("/chat/{conversation_id}/send")
async def send_message(
    conversation_id: str,
    message: str = Form(...),
    file_id: str | None = Form(None),
    team: CurrentTeam = Depends(require_team),
):
    assert_action_allowed("send_message")

    message = message.strip()
    if not message:
        return {
            "reply": "",
            "coaching_tip": None,
            "example_rewrite": None,
            "blocked": False,
            "artifacts": [],
        }

    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        conversation = await get_conversation_owned_by_team(
            conn, team.cohort_id, team.team_id, conversation_id
        )
        if conversation is None:
            raise HTTPException(status_code=404, detail="No such chat")
        conv_id = conversation_id

        # An attached file is looked up (and ownership-checked) here, not trusted from
        # the form alone — a stale or cross-team file_id is silently treated as "no
        # attachment" rather than erroring, since RLS already guarantees it can only ever
        # resolve to this team's own files.
        attached_image = None
        if file_id:
            file_row = await (
                await conn.execute(
                    "SELECT content_type, storage_key FROM team_files "
                    "WHERE id = %s AND cohort_id = %s AND team_id = %s AND kind = 'image'",
                    (file_id, team.cohort_id, team.team_id),
                )
            ).fetchone()
            if file_row is not None:
                attached_image = {"content_type": file_row[0], "storage_key": file_row[1]}

        budget_id, session_token_budget, tokens_used = await get_or_create_daily_budget(
            conn, team.cohort_id, team.team_id
        )

        (last_sent,) = await (
            await conn.execute(
                "SELECT max(created_at) FROM messages WHERE team_id = %s AND role = 'user'",
                (team.team_id,),
            )
        ).fetchone()
        if last_sent is not None:
            elapsed = (datetime.datetime.now(datetime.timezone.utc) - last_sent).total_seconds()
            if elapsed < MIN_SECONDS_BETWEEN_MESSAGES:
                return JSONResponse(
                    {
                        "reply": TOO_FAST_MESSAGE,
                        "coaching_tip": None,
                        "example_rewrite": None,
                        "blocked": True,
                        "tokens_used": tokens_used,
                        "session_token_budget": session_token_budget,
                        "budget_status": _budget_status(tokens_used, session_token_budget),
                        "artifacts": [],
                    },
                    status_code=429,
                )

        spent_micros, budget_cap_micros = await (
            await conn.execute(
                "SELECT spent_micros, budget_cap_micros FROM teams WHERE id = %s",
                (team.team_id,),
            )
        ).fetchone()

        if spent_micros >= budget_cap_micros:
            return JSONResponse(
                {
                    "reply": SAFETY_CAP_MESSAGE,
                    "coaching_tip": None,
                    "example_rewrite": None,
                    "blocked": True,
                    "tokens_used": tokens_used,
                    "session_token_budget": session_token_budget,
                    "budget_status": "exhausted",
                    "artifacts": [],
                },
                status_code=429,
            )
        if tokens_used >= session_token_budget:
            return JSONResponse(
                {
                    "reply": BUDGET_EXHAUSTED_MESSAGE,
                    "coaching_tip": None,
                    "example_rewrite": None,
                    "blocked": True,
                    "tokens_used": tokens_used,
                    "session_token_budget": session_token_budget,
                    "budget_status": "exhausted",
                    "artifacts": [],
                },
                status_code=429,
            )

        prior_rows = await (
            await conn.execute(
                "SELECT role, content FROM messages WHERE conversation_id = %s ORDER BY created_at",
                (conv_id,),
            )
        ).fetchall()

    # --- Precheck: safety category + coaching, outside any open DB connection ---
    precheck = await precheck_user_message(message)

    # Two independent reasons a message can be flagged on the row (moderation_flag /
    # moderation_category), but only one of them escalates. A content_flag (mature
    # content, an attempt to jailbreak the assistant) is visible to an instructor reading
    # the transcript — it does not page anyone, because Claude may well have handled it
    # fine on its own. Only a genuine safety concern creates a safety_escalations row.
    is_flagged = precheck.is_safety_concern or precheck.is_content_flagged
    moderation_category = (
        precheck.safety_category
        if precheck.is_safety_concern
        else precheck.content_flag
        if precheck.is_content_flagged
        else None
    )

    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        user_msg_id = (
            await (
                await conn.execute(
                    "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content, "
                    "moderation_flag, moderation_category, coaching_tip, coaching_example_rewrite, "
                    "attachment_file_id) "
                    "VALUES (%s, %s, %s, 'user', %s, %s, %s, %s, %s, %s) RETURNING id",
                    (
                        conv_id,
                        team.cohort_id,
                        team.team_id,
                        message,
                        is_flagged,
                        moderation_category,
                        precheck.coaching_tip,
                        precheck.example_rewrite,
                        file_id if attached_image else None,
                    ),
                )
            ).fetchone()
        )[0]

        if precheck.is_safety_concern:
            await conn.execute(
                "INSERT INTO safety_escalations (cohort_id, team_id, message_id, category) "
                "VALUES (%s, %s, %s, %s)",
                (team.cohort_id, team.team_id, user_msg_id, precheck.safety_category),
            )
            await notify_escalation(team.team_id, precheck.safety_category, str(user_msg_id))

        precheck_cost = haiku_4_5_cost_micros(precheck.input_tokens, precheck.output_tokens)
        precheck_tokens = precheck.input_tokens + precheck.output_tokens
        # Today's *shared* pool (team_daily_budgets) is what actually gates sending —
        # conversations.tokens_used is kept too, purely as a per-thread stat for the
        # admin review list, and never read for budget decisions.
        await conn.execute(
            "UPDATE team_daily_budgets SET tokens_used = tokens_used + %s WHERE id = %s",
            (precheck_tokens, budget_id),
        )
        await conn.execute(
            "UPDATE conversations SET tokens_used = tokens_used + %s WHERE id = %s",
            (precheck_tokens, conv_id),
        )
        await conn.execute(
            "UPDATE teams SET spent_micros = spent_micros + %s WHERE id = %s",
            (precheck_cost, team.team_id),
        )
        await conn.execute(
            "INSERT INTO usage_ledger (cohort_id, team_id, message_id, cost_micros) "
            "VALUES (%s, %s, %s, %s)",
            (team.cohort_id, team.team_id, user_msg_id, precheck_cost),
        )

    # --- Main reply + postcheck, outside any open DB connection ---
    # Older messages have their fenced code/pitch/webapp blocks stripped before being
    # resent as context — only the single most recent message keeps its full content.
    # Without this, an iterative "build a web app, then refine it" thread resends every
    # earlier draft in full on every turn: real Falcons usage showed input tokens growing
    # from under 1,000 to over 7,000 across 8 turns refining one web app, well before the
    # output itself got any more useful. Claude still sees the full natural-language
    # conversation (requirements, feedback, its own explanations) and the exact current
    # code (the most recent message) — what it loses is verbatim access to superseded
    # drafts, which are still visible to the student in the artifacts panel and the
    # stored transcript, just not re-billed on every subsequent turn.
    last_index = len(prior_rows) - 1
    history = [
        {
            "role": role,
            "content": content if i == last_index else strip_artifacts_for_display(content),
        }
        for i, (role, content) in enumerate(prior_rows)
    ]
    # An attached image is only ever included on the turn it was sent — older messages'
    # attachments are never resent (their text content carries the conversation forward),
    # same cost-control reasoning as stripping old code drafts above, and images are
    # heavier per-turn than a code block.
    if attached_image is not None:
        image_bytes = await download_bytes(attached_image["storage_key"])
        user_content = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": attached_image["content_type"],
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                },
            },
            {"type": "text", "text": message},
        ]
    else:
        user_content = message
    history.append({"role": "user", "content": user_content})

    try:
        reply = await get_reply(history)
    except Exception:
        # M10 hardening: any failure reaching Claude — auth, rate limit, connection,
        # timeout — must degrade to a friendly message, not a raw 500. Deliberately broad,
        # not just anthropic.APIError: the dry run caught the SDK raising a bare TypeError
        # ("Could not resolve authentication method") when no API key is configured,
        # which isn't an APIError subclass at all — proof that narrow typed catching
        # isn't sufficient for the one call in this app where failing ungracefully means
        # showing a raw error to a child. The recovery action is identical regardless of
        # cause, same reasoning as app/moderation.py's broad catches.
        # The student's message and the precheck's cost are already persisted above;
        # there's nothing to record for a reply that never arrived, so no assistant row
        # is written.
        updated_tokens_used = tokens_used + precheck_tokens
        return JSONResponse(
            {
                "reply": TALK_TO_CLAUDE_FAILED_MESSAGE,
                "coaching_tip": precheck.coaching_tip,
                "example_rewrite": precheck.example_rewrite,
                "blocked": True,
                "tokens_used": updated_tokens_used,
                "session_token_budget": session_token_budget,
                "budget_status": _budget_status(updated_tokens_used, session_token_budget),
                "artifacts": [],
            },
            status_code=502,
        )

    postcheck = await postcheck_assistant_reply(reply.text)

    # A blocked reply surfaces no artifacts — the real text (code included) is exactly
    # what failed the postcheck, so none of it should reach the student in any form.
    if postcheck.flagged:
        displayed_text = BLOCKED_REPLY_MESSAGE
        new_artifacts = []
    else:
        displayed_text = strip_artifacts_for_display(reply.text)
        new_artifacts = extract_artifacts(reply.text)

    # postcheck.safety_category defaults to the string "none" on a failed check (see
    # PostcheckResult in app/moderation.py), so it's never falsy — check .failed
    # explicitly rather than `or "postcheck_failed"`, which never fired.
    postcheck_category = "postcheck_failed" if postcheck.failed else postcheck.safety_category

    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        assistant_msg_id = (
            await (
                await conn.execute(
                    "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content, "
                    "input_tokens, output_tokens, moderation_flag, moderation_category) "
                    "VALUES (%s, %s, %s, 'assistant', %s, %s, %s, %s, %s) RETURNING id",
                    (
                        conv_id,
                        team.cohort_id,
                        team.team_id,
                        reply.text,
                        reply.input_tokens,
                        reply.output_tokens,
                        postcheck.flagged,
                        postcheck_category if postcheck.flagged else None,
                    ),
                )
            ).fetchone()
        )[0]

        if postcheck.flagged:
            await conn.execute(
                "INSERT INTO safety_escalations (cohort_id, team_id, message_id, category) "
                "VALUES (%s, %s, %s, %s)",
                (team.cohort_id, team.team_id, assistant_msg_id, postcheck_category),
            )
            await notify_escalation(team.team_id, postcheck_category, str(assistant_msg_id))

        reply_cost = sonnet_5_cost_micros(reply.input_tokens, reply.output_tokens)
        postcheck_cost = haiku_4_5_cost_micros(postcheck.input_tokens, postcheck.output_tokens)
        total_cost = reply_cost + postcheck_cost
        total_tokens = reply.input_tokens + reply.output_tokens + postcheck.input_tokens + postcheck.output_tokens

        await conn.execute(
            "UPDATE team_daily_budgets SET tokens_used = tokens_used + %s WHERE id = %s",
            (total_tokens, budget_id),
        )
        await conn.execute(
            "UPDATE conversations SET tokens_used = tokens_used + %s WHERE id = %s",
            (total_tokens, conv_id),
        )
        await conn.execute(
            "UPDATE teams SET spent_micros = spent_micros + %s WHERE id = %s",
            (total_cost, team.team_id),
        )
        await conn.execute(
            "INSERT INTO usage_ledger (cohort_id, team_id, message_id, cost_micros) "
            "VALUES (%s, %s, %s, %s)",
            (team.cohort_id, team.team_id, assistant_msg_id, total_cost),
        )

    updated_tokens_used = tokens_used + precheck_tokens + total_tokens

    return {
        "reply": displayed_text,
        "coaching_tip": precheck.coaching_tip,
        "example_rewrite": precheck.example_rewrite,
        "blocked": postcheck.flagged,
        "tokens_used": updated_tokens_used,
        "session_token_budget": session_token_budget,
        "budget_status": _budget_status(updated_tokens_used, session_token_budget),
        "artifacts": new_artifacts,
    }
