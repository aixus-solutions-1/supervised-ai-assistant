"""Shared conversation lookup — used by both the chat flow (app_user) and the admin
"add budget" action (app_admin), which is why it moved out of app/routers/chat.py once a
second caller appeared.
"""

from __future__ import annotations

import datetime


async def get_or_create_conversation(conn, cohort_id: str, team_id: str):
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

    return await (
        await conn.execute(
            "SELECT id, session_token_budget, tokens_used FROM conversations "
            "WHERE cohort_id = %s AND team_id = %s AND session_label = %s",
            (cohort_id, team_id, today),
        )
    ).fetchone()
