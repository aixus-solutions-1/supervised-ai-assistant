"""Chat threads and the shared daily budget — two separate concerns that used to be one
row (see migrations/0010_multiple_conversations.sql):

- A "conversation" is a named chat thread (app/routers/chat.py lets a team start several,
  switch between them, and come back to an old one days later). It never expires on its
  own and carries no budget of its own.
- team_daily_budgets is the thing that actually resets every day and is shared: the token
  budget for a (team, calendar day), used no matter which thread a message is posted to.
  Starting a new chat for a different topic doesn't buy a team more total AI spend.

Used by both the chat flow (app_user) and the admin "add budget" action (app_admin).
"""

from __future__ import annotations

import datetime


async def get_or_create_daily_budget(conn, cohort_id: str, team_id: str):
    """Returns (id, session_token_budget, tokens_used) for today's shared budget pool,
    creating it from the team's default session_token_budget if today's row doesn't
    exist yet. Race-safe the same way the old per-day conversation lookup was: INSERT
    ... ON CONFLICT DO NOTHING, then re-select, so two concurrent first-messages-of-the-
    day can't create two rows for the same (team, date).
    """
    today = datetime.date.today()

    row = await (
        await conn.execute(
            "SELECT id, session_token_budget, tokens_used FROM team_daily_budgets "
            "WHERE cohort_id = %s AND team_id = %s AND usage_date = %s",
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
            "INSERT INTO team_daily_budgets (cohort_id, team_id, usage_date, session_token_budget) "
            "VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (cohort_id, team_id, usage_date) DO NOTHING "
            "RETURNING id, session_token_budget, tokens_used",
            (cohort_id, team_id, today, default_budget),
        )
    ).fetchone()
    if inserted is not None:
        return inserted

    return await (
        await conn.execute(
            "SELECT id, session_token_budget, tokens_used FROM team_daily_budgets "
            "WHERE cohort_id = %s AND team_id = %s AND usage_date = %s",
            (cohort_id, team_id, today),
        )
    ).fetchone()


async def list_conversations(conn, cohort_id: str, team_id: str):
    """Every chat thread for a team, newest-activity-first, for the chat-switcher menu.
    `last_activity` falls back to started_at for a brand-new thread with no messages yet.
    """
    return await (
        await conn.execute(
            "SELECT c.id, c.title, c.started_at, "
            "COALESCE((SELECT max(m.created_at) FROM messages m WHERE m.conversation_id = c.id), c.started_at) "
            "AS last_activity "
            "FROM conversations c WHERE c.cohort_id = %s AND c.team_id = %s "
            "ORDER BY last_activity DESC",
            (cohort_id, team_id),
        )
    ).fetchall()


async def create_conversation(conn, cohort_id: str, team_id: str, title: str | None = None):
    """Starts a brand-new chat thread. No day-uniqueness constraint here anymore — a team
    can start as many as they want; only the shared daily budget caps total usage.
    """
    today = datetime.date.today().isoformat()
    row = await (
        await conn.execute(
            "INSERT INTO conversations (cohort_id, team_id, session_label, title) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (cohort_id, team_id, today, title),
        )
    ).fetchone()
    return row[0]


async def get_default_conversation_id(conn, cohort_id: str, team_id: str) -> str:
    """The thread to open when a team hasn't picked a specific one — their most recently
    active chat, or a brand-new first chat if they have none yet.
    """
    conversations = await list_conversations(conn, cohort_id, team_id)
    if conversations:
        return conversations[0][0]
    return await create_conversation(conn, cohort_id, team_id)


async def rename_conversation(conn, cohort_id: str, team_id: str, conversation_id: str, title: str | None) -> bool:
    """Renames a thread if it belongs to this team. Returns whether a row was updated,
    so the caller can 404 on a conversation_id that isn't this team's.
    """
    result = await conn.execute(
        "UPDATE conversations SET title = %s WHERE id = %s AND cohort_id = %s AND team_id = %s",
        (title, conversation_id, cohort_id, team_id),
    )
    return result.rowcount > 0


async def get_conversation_owned_by_team(conn, cohort_id: str, team_id: str, conversation_id: str):
    """Returns (id, title) if conversation_id belongs to this team, else None — a team
    must never be able to open another team's chat by guessing its id. RLS already scopes
    every query to the connection's tenant context, so this is a defense-in-depth
    existence check as much as an ownership one.
    """
    return await (
        await conn.execute(
            "SELECT id, title FROM conversations WHERE id = %s AND cohort_id = %s AND team_id = %s",
            (conversation_id, cohort_id, team_id),
        )
    ).fetchone()
