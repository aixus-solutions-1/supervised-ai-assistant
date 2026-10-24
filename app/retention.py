"""Retention and deletion — two deliberately different actions:

1. sweep_expired_conversations(): a routine age-based sweep. Hard-deletes conversations
   (and everything under them) for cohorts that ended more than RETENTION_DAYS ago.
   Conversations with a safety_escalation attached are SKIPPED — an incident record
   shouldn't be silently destroyed by an automated, age-based cleanup nobody specifically
   reviewed.
2. delete_team_data(): an explicit, deliberate deletion of one team's data for a
   withdrawal or parent request. Deletes escalations too — this is a conscious, named
   action triggered by an actual request, not an automated sweep, so there's no reason to
   hold anything back.

What this does NOT remove: Railway/Postgres's own backup/point-in-time-recovery window. A
hard DELETE here is immediate and real in the live database, but backup copies persist for
the provider's own retention window regardless. Don't describe either action to a parent
as "permanently and completely gone everywhere" without that caveat.
"""

from __future__ import annotations

import datetime
import logging

from app.storage import delete_object

logger = logging.getLogger("retention")

RETENTION_DAYS = 90


async def _delete_conversations(conn, conversation_ids: list) -> None:
    if not conversation_ids:
        return
    await conn.execute(
        "DELETE FROM usage_ledger WHERE message_id IN "
        "(SELECT id FROM messages WHERE conversation_id = ANY(%s))",
        (conversation_ids,),
    )
    await conn.execute(
        "DELETE FROM safety_escalations WHERE message_id IN "
        "(SELECT id FROM messages WHERE conversation_id = ANY(%s))",
        (conversation_ids,),
    )
    await conn.execute(
        "DELETE FROM instructor_access_log WHERE conversation_id = ANY(%s)", (conversation_ids,)
    )
    await conn.execute("DELETE FROM messages WHERE conversation_id = ANY(%s)", (conversation_ids,))
    await conn.execute("DELETE FROM conversations WHERE id = ANY(%s)", (conversation_ids,))


async def _delete_team_daily_budgets_by_cohort(conn, cohort_ids: list) -> None:
    # team_daily_budgets (M11: shared daily budget pool, see migrations/0010) is keyed by
    # cohort_id/team_id/date, not by conversation_id, so it's cleaned up independently of
    # _delete_conversations rather than alongside it.
    if not cohort_ids:
        return
    await conn.execute(
        "DELETE FROM budget_overrides WHERE team_daily_budget_id IN "
        "(SELECT id FROM team_daily_budgets WHERE cohort_id = ANY(%s))",
        (cohort_ids,),
    )
    await conn.execute("DELETE FROM team_daily_budgets WHERE cohort_id = ANY(%s)", (cohort_ids,))


async def _delete_team_daily_budgets_by_team(conn, team_id: str) -> None:
    await conn.execute(
        "DELETE FROM budget_overrides WHERE team_daily_budget_id IN "
        "(SELECT id FROM team_daily_budgets WHERE team_id = %s)",
        (team_id,),
    )
    await conn.execute("DELETE FROM team_daily_budgets WHERE team_id = %s", (team_id,))


async def _delete_team_files(conn, storage_keys: list) -> None:
    # Bucket objects first — if this crashes partway, a leftover object in the bucket
    # with no metadata row is harmless clutter; a metadata row with no bucket object
    # would be a dangling reference an admin might later try to download.
    for storage_key in storage_keys:
        await delete_object(storage_key)


async def _delete_team_files_by_cohort(conn, cohort_ids: list) -> None:
    if not cohort_ids:
        return
    # Unlike the team-scoped deletion below, this only removes files no surviving
    # message still references — the age-based sweep can leave a conversation (and its
    # messages) in place when a safety escalation is attached, and a file that
    # conversation's message attached shouldn't be pulled out from under it.
    rows = await (
        await conn.execute(
            "SELECT id, storage_key FROM team_files WHERE cohort_id = ANY(%s) "
            "AND id NOT IN (SELECT attachment_file_id FROM messages WHERE attachment_file_id IS NOT NULL)",
            (cohort_ids,),
        )
    ).fetchall()
    if not rows:
        return
    file_ids = [row[0] for row in rows]
    await _delete_team_files(conn, [row[1] for row in rows])
    await conn.execute("DELETE FROM team_files WHERE id = ANY(%s)", (file_ids,))


async def _delete_team_files_by_team(conn, team_id: str) -> None:
    # Called after _delete_conversations has already removed every message for this
    # team, so no attachment_file_id reference can still be pointing at these rows.
    rows = await (
        await conn.execute("SELECT id, storage_key FROM team_files WHERE team_id = %s", (team_id,))
    ).fetchall()
    if not rows:
        return
    file_ids = [row[0] for row in rows]
    await _delete_team_files(conn, [row[1] for row in rows])
    await conn.execute("DELETE FROM team_files WHERE id = ANY(%s)", (file_ids,))


async def sweep_expired_conversations(conn) -> dict:
    """Routine 90-day retention sweep, run manually by an admin (no scheduled job yet —
    fine at this scale per PHASE1_TASKS.md M9). Returns how many conversations were
    deleted and how many were skipped because a safety escalation is attached.
    """
    cutoff = datetime.date.today() - datetime.timedelta(days=RETENTION_DAYS)

    expired_cohorts = await (
        await conn.execute("SELECT id FROM cohorts WHERE ends_on < %s", (cutoff,))
    ).fetchall()
    expired_cohort_ids = [row[0] for row in expired_cohorts]
    await _delete_team_daily_budgets_by_cohort(conn, expired_cohort_ids)
    await _delete_team_files_by_cohort(conn, expired_cohort_ids)

    eligible = await (
        await conn.execute(
            "SELECT c.id FROM conversations c JOIN cohorts co ON co.id = c.cohort_id "
            "WHERE co.ends_on < %s",
            (cutoff,),
        )
    ).fetchall()
    eligible_ids = [row[0] for row in eligible]

    if not eligible_ids:
        return {"deleted": 0, "skipped": 0}

    with_escalations = await (
        await conn.execute(
            "SELECT DISTINCT m.conversation_id FROM messages m "
            "JOIN safety_escalations se ON se.message_id = m.id "
            "WHERE m.conversation_id = ANY(%s)",
            (eligible_ids,),
        )
    ).fetchall()
    skip_ids = {row[0] for row in with_escalations}

    to_delete = [cid for cid in eligible_ids if cid not in skip_ids]
    await _delete_conversations(conn, to_delete)

    logger.warning(
        "Retention sweep: deleted %d conversation(s) older than %d days (cohort end), "
        "skipped %d with safety escalations attached",
        len(to_delete),
        RETENTION_DAYS,
        len(skip_ids),
    )

    return {"deleted": len(to_delete), "skipped": len(skip_ids)}


async def delete_team_data(conn, team_id: str) -> int:
    """Explicit per-team deletion — a withdrawal or parent request. Unlike the routine
    sweep, this deletes safety escalations too, since it's a conscious, logged action
    about one specific team, not an automated age-based cleanup.
    """
    rows = await (
        await conn.execute("SELECT id FROM conversations WHERE team_id = %s", (team_id,))
    ).fetchall()
    conversation_ids = [row[0] for row in rows]

    await _delete_conversations(conn, conversation_ids)
    await _delete_team_daily_budgets_by_team(conn, team_id)
    await _delete_team_files_by_team(conn, team_id)

    logger.warning(
        "Deleted all conversation data for team %s (%d conversation(s))",
        team_id,
        len(conversation_ids),
    )

    return len(conversation_ids)
