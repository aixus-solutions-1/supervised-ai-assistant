"""RLS isolation test — Python port of the cockpit's scripts/test-rls.mjs
(see the internal cockpit review).

Connects as app_user, never the owner, and proves one team cannot read another team's
rows even when asked for by exact ID. Deliberately does NOT import app/db.py's
tenant_connection() helper — the session-local set_config call is re-implemented inline
here, so this test doesn't trust the thing it's testing. Run after every schema change
that touches isolation, before any real student data goes anywhere near this schema.
"""

from __future__ import annotations

import os

import psycopg
import pytest


def _owner_conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


def _app_user_conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL_APP"])


def _as_team(cohort_id: str, team_id: str) -> psycopg.Connection:
    conn = _app_user_conn()
    conn.execute("SELECT set_config('app.current_cohort', %s, true)", (str(cohort_id),))
    conn.execute("SELECT set_config('app.current_team', %s, true)", (str(team_id),))
    return conn


@pytest.fixture
def two_teams():
    """Two teams in one cohort, one conversation and one message each — created as the
    owner role (app_user can't INSERT into cohorts/teams), cleaned up after the test.
    """
    with _owner_conn() as conn:
        cohort_id = conn.execute(
            "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s) RETURNING id",
            ("rls-test-cohort", "2026-10-01", "2026-11-30"),
        ).fetchone()[0]

        team_a_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed) "
            "VALUES (%s, %s, %s, true) RETURNING id",
            (cohort_id, "rls-test-team-a", "not-a-real-hash"),
        ).fetchone()[0]
        team_b_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed) "
            "VALUES (%s, %s, %s, true) RETURNING id",
            (cohort_id, "rls-test-team-b", "not-a-real-hash"),
        ).fetchone()[0]

        conv_a_id = conn.execute(
            "INSERT INTO conversations (cohort_id, team_id, session_label, session_token_budget) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (cohort_id, team_a_id, "week-4", 20000),
        ).fetchone()[0]
        conv_b_id = conn.execute(
            "INSERT INTO conversations (cohort_id, team_id, session_label, session_token_budget) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (cohort_id, team_b_id, "week-4", 20000),
        ).fetchone()[0]

        msg_a_id = conn.execute(
            "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content) "
            "VALUES (%s, %s, %s, 'user', %s) RETURNING id",
            (conv_a_id, cohort_id, team_a_id, "team A's secret message"),
        ).fetchone()[0]
        msg_b_id = conn.execute(
            "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content) "
            "VALUES (%s, %s, %s, 'user', %s) RETURNING id",
            (conv_b_id, cohort_id, team_b_id, "team B's secret message"),
        ).fetchone()[0]

    yield {
        "cohort_id": cohort_id,
        "team_a_id": team_a_id,
        "team_b_id": team_b_id,
        "conv_a_id": conv_a_id,
        "conv_b_id": conv_b_id,
        "msg_a_id": msg_a_id,
        "msg_b_id": msg_b_id,
    }

    with _owner_conn() as conn:
        conn.execute("DELETE FROM messages WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM conversations WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


def test_team_cannot_read_other_teams_conversation(two_teams):
    conn = _as_team(two_teams["cohort_id"], two_teams["team_a_id"])
    try:
        rows = conn.execute(
            "SELECT id FROM conversations WHERE id = %s", (two_teams["conv_b_id"],)
        ).fetchall()
        assert rows == [], "Team A could read Team B's conversation by direct ID — RLS is broken"

        own_rows = conn.execute(
            "SELECT id FROM conversations WHERE id = %s", (two_teams["conv_a_id"],)
        ).fetchall()
        assert len(own_rows) == 1, "Team A could not read its own conversation — RLS is too strict"
    finally:
        conn.close()


def test_team_cannot_read_other_teams_message(two_teams):
    conn = _as_team(two_teams["cohort_id"], two_teams["team_a_id"])
    try:
        rows = conn.execute(
            "SELECT id, content FROM messages WHERE id = %s", (two_teams["msg_b_id"],)
        ).fetchall()
        assert rows == [], "Team A could read Team B's message by direct ID — RLS is broken"
    finally:
        conn.close()


def test_team_cannot_insert_message_for_another_team(two_teams):
    """The WITH CHECK clause, not just USING — a team scoped to A must not be able to
    write a row claiming to belong to B, even if it supplies B's IDs directly.
    """
    conn = _as_team(two_teams["cohort_id"], two_teams["team_a_id"])
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content) "
                "VALUES (%s, %s, %s, 'user', %s)",
                (
                    two_teams["conv_b_id"],
                    two_teams["cohort_id"],
                    two_teams["team_b_id"],
                    "forged message",
                ),
            )
    finally:
        conn.close()


def test_team_can_update_own_spend_but_not_other_columns(two_teams):
    """app_user has a column-scoped UPDATE grant on teams (migration 0006) — it can
    increment its own spent_micros (the chat flow does this after every message) but
    must not be able to touch pin_hash, consent_confirmed, or budget_cap_micros, even on
    its own row. A blanket UPDATE grant would let a compromised request rewrite its own
    consent flag or budget cap.
    """
    conn = _app_user_conn()
    try:
        conn.execute(
            "UPDATE teams SET spent_micros = spent_micros + 100 WHERE id = %s",
            (two_teams["team_a_id"],),
        )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "UPDATE teams SET consent_confirmed = false WHERE id = %s",
                (two_teams["team_a_id"],),
            )
    finally:
        conn.close()


def test_app_user_without_tenant_context_sees_nothing():
    """If set_config was never called (an app bug), app_user must see nothing, not
    everything — the fail-closed behavior current_setting(..., true) gives us when it
    returns NULL rather than raising.
    """
    conn = _app_user_conn()
    try:
        rows = conn.execute("SELECT id FROM conversations").fetchall()
        assert rows == [], "app_user without tenant context could read rows — fail-closed is broken"
    finally:
        conn.close()


def test_admin_can_read_across_teams(two_teams):
    """Documents the intended admin bypass — not a bug, it's the instructor review
    surface's access path (PHASE1_TASKS.md M8). If this starts failing, someone tightened
    the admin policy without updating the review feature to match.
    """
    conn = psycopg.connect(os.environ["DATABASE_URL_ADMIN"])
    try:
        rows = conn.execute(
            "SELECT id FROM conversations WHERE id IN (%s, %s)",
            (two_teams["conv_a_id"], two_teams["conv_b_id"]),
        ).fetchall()
        assert len(rows) == 2, "app_admin could not read across teams — review surface would break"
    finally:
        conn.close()


def test_admin_can_grant_budget_but_not_touch_tokens_used(two_teams):
    """app_admin has a column-scoped UPDATE grant on conversations (migration 0008) for
    the "add budget" action — it can raise session_token_budget but must not be able to
    touch tokens_used, which must only ever reflect real student-side consumption tracked
    by app_user. A blanket UPDATE grant would let an admin action corrupt usage records.
    """
    conn = psycopg.connect(os.environ["DATABASE_URL_ADMIN"])
    try:
        conn.execute(
            "UPDATE conversations SET session_token_budget = session_token_budget + 500 WHERE id = %s",
            (two_teams["conv_a_id"],),
        )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "UPDATE conversations SET tokens_used = 0 WHERE id = %s",
                (two_teams["conv_a_id"],),
            )
    finally:
        conn.close()
