"""Integration tests for the instructor review surface (M8): the transcript list, the
transcript view (and its access log), and the safety-escalation inbox + acknowledgment —
all against a live local Postgres via the real HTTP routes.
"""

from __future__ import annotations

import os

import psycopg
import pyotp
import pytest
from fastapi.testclient import TestClient

from app.auth import encrypt_totp_secret, hash_secret
from app.main import app


def _owner_conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


@pytest.fixture
def admin_fixture():
    raw_totp_secret = pyotp.random_base32()
    password = "TestAdminPass123!"
    with _owner_conn() as conn:
        admin_id = conn.execute(
            "INSERT INTO admins (username, password_hash, totp_secret) VALUES (%s, %s, %s) RETURNING id",
            ("reviewtestadmin", hash_secret(password), encrypt_totp_secret(raw_totp_secret)),
        ).fetchone()[0]

    yield {"admin_id": admin_id, "username": "reviewtestadmin", "password": password, "totp_secret": raw_totp_secret}

    with _owner_conn() as conn:
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'admin' AND identifier = %s",
            ("reviewtestadmin",),
        )
        conn.execute("DELETE FROM instructor_access_log WHERE admin_id = %s", (admin_id,))
        conn.execute("DELETE FROM admins WHERE id = %s", (admin_id,))


@pytest.fixture
def conversation_fixture():
    with _owner_conn() as conn:
        cohort_id = conn.execute(
            "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s) RETURNING id",
            ("review-test-cohort", "2026-10-01", "2026-11-30"),
        ).fetchone()[0]
        team_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed) "
            "VALUES (%s, %s, %s, true) RETURNING id",
            (cohort_id, "REVIEWTEST01", hash_secret("1234")),
        ).fetchone()[0]
        conv_id = conn.execute(
            "INSERT INTO conversations (cohort_id, team_id, session_label, session_token_budget) "
            "VALUES (%s, %s, '2026-10-03', 20000) RETURNING id",
            (cohort_id, team_id),
        ).fetchone()[0]
        user_msg_id = conn.execute(
            "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content, "
            "coaching_tip, coaching_example_rewrite) VALUES (%s, %s, %s, 'user', %s, %s, %s) "
            "RETURNING id",
            (conv_id, cohort_id, team_id, "it doesn't work", "Be more specific next time.", "My sprite doesn't move."),
        ).fetchone()[0]
        flagged_msg_id = conn.execute(
            "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content, "
            "moderation_flag, moderation_category) VALUES (%s, %s, %s, 'assistant', %s, true, %s) "
            "RETURNING id",
            (conv_id, cohort_id, team_id, "a real distressing reply", "inappropriate_content"),
        ).fetchone()[0]
        escalation_id = conn.execute(
            "INSERT INTO safety_escalations (cohort_id, team_id, message_id, category) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (cohort_id, team_id, flagged_msg_id, "inappropriate_content"),
        ).fetchone()[0]

    yield {
        "cohort_id": cohort_id,
        "team_id": team_id,
        "conv_id": conv_id,
        "user_msg_id": user_msg_id,
        "flagged_msg_id": flagged_msg_id,
        "escalation_id": escalation_id,
    }

    with _owner_conn() as conn:
        conn.execute("DELETE FROM safety_escalations WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM instructor_access_log WHERE conversation_id = %s", (conv_id,))
        conn.execute("DELETE FROM messages WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM conversations WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


def _admin_login(client: TestClient, username: str, password: str, totp_secret: str) -> None:
    code = pyotp.TOTP(totp_secret).now()
    resp = client.post(
        "/admin/login",
        data={"username": username, "password": password, "totp_code": code},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text


def test_review_list_shows_conversation(admin_fixture, conversation_fixture):
    client = TestClient(app)
    _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    resp = client.get("/admin/review")
    assert resp.status_code == 200
    assert "REVIEWTEST01" in resp.text
    assert "review-test-cohort" in resp.text


def test_transcript_view_shows_messages_and_logs_access(admin_fixture, conversation_fixture):
    client = TestClient(app)
    _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    resp = client.get(f"/admin/review/{conversation_fixture['conv_id']}")
    assert resp.status_code == 200
    assert "it doesn&#39;t work" in resp.text or "it doesn't work" in resp.text
    assert "Be more specific next time." in resp.text
    assert "a real distressing reply" in resp.text
    assert "FLAGGED" in resp.text

    with _owner_conn() as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM instructor_access_log WHERE admin_id = %s AND conversation_id = %s",
            (admin_fixture["admin_id"], conversation_fixture["conv_id"]),
        ).fetchone()
        assert count == 1


def test_escalations_inbox_lists_and_acknowledges(admin_fixture, conversation_fixture):
    client = TestClient(app)
    _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    resp = client.get("/admin/escalations")
    assert resp.status_code == 200
    assert "inappropriate_content" in resp.text
    assert "REVIEWTEST01" in resp.text

    ack_resp = client.post(
        f"/admin/escalations/{conversation_fixture['escalation_id']}/acknowledge",
        follow_redirects=False,
    )
    assert ack_resp.status_code == 303

    with _owner_conn() as conn:
        (acknowledged_by, acknowledged_at) = conn.execute(
            "SELECT acknowledged_by, acknowledged_at FROM safety_escalations WHERE id = %s",
            (conversation_fixture["escalation_id"],),
        ).fetchone()
        assert str(acknowledged_by) == str(admin_fixture["admin_id"])
        assert acknowledged_at is not None


def test_dashboard_shows_unacknowledged_escalation_count(admin_fixture, conversation_fixture):
    client = TestClient(app)
    _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    # The dashboard's count is deliberately global (an admin oversees every cohort), so
    # asserting a hardcoded "1" is fragile against anything else unacknowledged in a
    # shared dev database — compare against an independently queried true count instead,
    # which still catches a real regression without false-failing on unrelated state.
    with _owner_conn() as conn:
        (expected_count,) = conn.execute(
            "SELECT count(*) FROM safety_escalations WHERE acknowledged_at IS NULL"
        ).fetchone()
    assert expected_count >= 1  # the fixture's own escalation, at minimum

    resp = client.get("/admin")
    assert resp.status_code == 200
    assert f"{expected_count} unacknowledged" in resp.text
