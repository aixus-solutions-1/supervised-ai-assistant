"""Tests for app/retention.py and its admin routes — against a live local Postgres,
through the real app_admin role, not mocked. Given migration 0009 needed both a GRANT and
a matching RLS policy to actually work (see M6's bug in PHASE1_TASKS.md), these
deliberately re-query via a separate owner connection after each action rather than
trusting that "no exception was raised" means the delete actually happened.
"""

from __future__ import annotations

import datetime
import os

import psycopg
import pyotp
import pytest
from fastapi.testclient import TestClient

from app.auth import encrypt_totp_secret, hash_secret
from app.db import admin_connection
from app.main import app
from app.retention import delete_team_data, sweep_expired_conversations


def _owner_conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


def _make_cohort_with_conversation(conn, *, ends_days_ago: int, with_escalation: bool, team_code: str):
    ends_on = datetime.date.today() - datetime.timedelta(days=ends_days_ago)
    starts_on = ends_on - datetime.timedelta(days=42)

    cohort_id = conn.execute(
        "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s) RETURNING id",
        ("retention-test-cohort", starts_on, ends_on),
    ).fetchone()[0]
    team_id = conn.execute(
        "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed) "
        "VALUES (%s, %s, %s, true) RETURNING id",
        (cohort_id, team_code, hash_secret("1234")),
    ).fetchone()[0]
    conv_id = conn.execute(
        "INSERT INTO conversations (cohort_id, team_id, session_label, session_token_budget) "
        "VALUES (%s, %s, 'test-session', 20000) RETURNING id",
        (cohort_id, team_id),
    ).fetchone()[0]
    msg_id = conn.execute(
        "INSERT INTO messages (conversation_id, cohort_id, team_id, role, content) "
        "VALUES (%s, %s, %s, 'user', 'a message') RETURNING id",
        (conv_id, cohort_id, team_id),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO usage_ledger (cohort_id, team_id, message_id, cost_micros) VALUES (%s, %s, %s, 10)",
        (cohort_id, team_id, msg_id),
    )

    if with_escalation:
        conn.execute(
            "INSERT INTO safety_escalations (cohort_id, team_id, message_id, category) "
            "VALUES (%s, %s, %s, 'self_harm')",
            (cohort_id, team_id, msg_id),
        )

    return {"cohort_id": cohort_id, "team_id": team_id, "conv_id": conv_id, "msg_id": msg_id}


def _conversation_exists(conv_id) -> bool:
    with _owner_conn() as conn:
        row = conn.execute("SELECT 1 FROM conversations WHERE id = %s", (conv_id,)).fetchone()
        return row is not None


def _cleanup(cohort_id) -> None:
    with _owner_conn() as conn:
        conn.execute("DELETE FROM safety_escalations WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM usage_ledger WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM instructor_access_log WHERE conversation_id IN "
                      "(SELECT id FROM conversations WHERE cohort_id = %s)", (cohort_id,))
        conn.execute("DELETE FROM budget_overrides WHERE cohort_id = %s", (cohort_id,))
        conn.execute("UPDATE messages SET attachment_file_id = NULL WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM team_files WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM messages WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM conversations WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_sweep_deletes_old_conversation_without_escalation():
    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=120, with_escalation=False, team_code="RETOLD01"
        )
    try:
        async with admin_connection() as conn:
            summary = await sweep_expired_conversations(conn)

        assert summary["deleted"] >= 1
        assert not _conversation_exists(fixture["conv_id"])

        with _owner_conn() as owner:
            (count,) = owner.execute(
                "SELECT count(*) FROM usage_ledger WHERE message_id = %s", (fixture["msg_id"],)
            ).fetchone()
            assert count == 0
    finally:
        _cleanup(fixture["cohort_id"])


@pytest.mark.anyio
async def test_sweep_skips_conversation_with_escalation():
    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=120, with_escalation=True, team_code="RETESC01"
        )
    try:
        async with admin_connection() as conn:
            summary = await sweep_expired_conversations(conn)

        assert summary["skipped"] >= 1
        assert _conversation_exists(fixture["conv_id"])
    finally:
        _cleanup(fixture["cohort_id"])


@pytest.mark.anyio
async def test_sweep_does_not_touch_recent_cohort():
    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=10, with_escalation=False, team_code="RETNEW01"
        )
    try:
        async with admin_connection() as conn:
            await sweep_expired_conversations(conn)

        assert _conversation_exists(fixture["conv_id"])
    finally:
        _cleanup(fixture["cohort_id"])


@pytest.mark.anyio
async def test_delete_team_data_removes_everything_including_escalations():
    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=5, with_escalation=True, team_code="RETDEL01"
        )
    try:
        async with admin_connection() as conn:
            deleted_count = await delete_team_data(conn, str(fixture["team_id"]))

        assert deleted_count == 1
        assert not _conversation_exists(fixture["conv_id"])

        with _owner_conn() as owner:
            (msg_count,) = owner.execute(
                "SELECT count(*) FROM messages WHERE team_id = %s", (fixture["team_id"],)
            ).fetchone()
            (escalation_count,) = owner.execute(
                "SELECT count(*) FROM safety_escalations WHERE team_id = %s", (fixture["team_id"],)
            ).fetchone()
            (ledger_count,) = owner.execute(
                "SELECT count(*) FROM usage_ledger WHERE team_id = %s", (fixture["team_id"],)
            ).fetchone()
            assert msg_count == 0
            assert escalation_count == 0
            assert ledger_count == 0
    finally:
        _cleanup(fixture["cohort_id"])


@pytest.mark.anyio
async def test_sweep_deletes_team_files_for_expired_cohort(monkeypatch):
    deleted_keys = []

    async def _fake_delete_object(storage_key):
        deleted_keys.append(storage_key)

    monkeypatch.setattr("app.retention.delete_object", _fake_delete_object)

    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=120, with_escalation=False, team_code="RETFILE1"
        )
        file_id = owner.execute(
            "INSERT INTO team_files (cohort_id, team_id, filename, content_type, size_bytes, "
            "storage_key, kind) VALUES (%s, %s, 'mockup.png', 'image/png', 10, %s, 'image') "
            "RETURNING id",
            (fixture["cohort_id"], fixture["team_id"], "test-storage-key-1"),
        ).fetchone()[0]
    try:
        async with admin_connection() as conn:
            await sweep_expired_conversations(conn)

        assert deleted_keys == ["test-storage-key-1"]
        with _owner_conn() as owner:
            (count,) = owner.execute("SELECT count(*) FROM team_files WHERE id = %s", (file_id,)).fetchone()
            assert count == 0
    finally:
        _cleanup(fixture["cohort_id"])


@pytest.mark.anyio
async def test_sweep_keeps_file_still_referenced_by_an_escalated_message(monkeypatch):
    monkeypatch.setattr("app.retention.delete_object", lambda storage_key: _noop())

    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=120, with_escalation=True, team_code="RETFILE2"
        )
        file_id = owner.execute(
            "INSERT INTO team_files (cohort_id, team_id, filename, content_type, size_bytes, "
            "storage_key, kind) VALUES (%s, %s, 'mockup.png', 'image/png', 10, %s, 'image') "
            "RETURNING id",
            (fixture["cohort_id"], fixture["team_id"], "test-storage-key-2"),
        ).fetchone()[0]
        owner.execute(
            "UPDATE messages SET attachment_file_id = %s WHERE id = %s", (file_id, fixture["msg_id"])
        )
    try:
        async with admin_connection() as conn:
            await sweep_expired_conversations(conn)

        # The conversation (and its message) survived because of the escalation — the
        # file that message attaches must not be pulled out from under it.
        with _owner_conn() as owner:
            (count,) = owner.execute("SELECT count(*) FROM team_files WHERE id = %s", (file_id,)).fetchone()
            assert count == 1
    finally:
        _cleanup(fixture["cohort_id"])


@pytest.mark.anyio
async def test_delete_team_data_removes_team_files(monkeypatch):
    deleted_keys = []

    async def _fake_delete_object(storage_key):
        deleted_keys.append(storage_key)

    monkeypatch.setattr("app.retention.delete_object", _fake_delete_object)

    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=5, with_escalation=False, team_code="RETFILE3"
        )
        owner.execute(
            "INSERT INTO team_files (cohort_id, team_id, filename, content_type, size_bytes, "
            "storage_key, kind) VALUES (%s, %s, 'mockup.png', 'image/png', 10, %s, 'image')",
            (fixture["cohort_id"], fixture["team_id"], "test-storage-key-3"),
        )
    try:
        async with admin_connection() as conn:
            await delete_team_data(conn, str(fixture["team_id"]))

        assert deleted_keys == ["test-storage-key-3"]
        with _owner_conn() as owner:
            (count,) = owner.execute(
                "SELECT count(*) FROM team_files WHERE team_id = %s", (fixture["team_id"],)
            ).fetchone()
            assert count == 0
    finally:
        _cleanup(fixture["cohort_id"])


async def _noop():
    pass


@pytest.fixture
def admin_fixture():
    raw_totp_secret = pyotp.random_base32()
    password = "TestAdminPass123!"
    with _owner_conn() as conn:
        admin_id = conn.execute(
            "INSERT INTO admins (username, password_hash, totp_secret) VALUES (%s, %s, %s) RETURNING id",
            ("retentiontestadmin", hash_secret(password), encrypt_totp_secret(raw_totp_secret)),
        ).fetchone()[0]

    yield {"admin_id": admin_id, "username": "retentiontestadmin", "password": password, "totp_secret": raw_totp_secret}

    with _owner_conn() as conn:
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'admin' AND identifier = %s",
            ("retentiontestadmin",),
        )
        conn.execute("DELETE FROM admins WHERE id = %s", (admin_id,))


def _admin_login(client: TestClient, username: str, password: str, totp_secret: str) -> None:
    code = pyotp.TOTP(totp_secret).now()
    resp = client.post(
        "/admin/login",
        data={"username": username, "password": password, "totp_code": code},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text


def test_delete_team_data_route_rejects_wrong_confirmation_code(admin_fixture):
    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=5, with_escalation=False, team_code="RETHTTP1"
        )
    try:
        client = TestClient(app)
        _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

        resp = client.post(
            f"/admin/teams/{fixture['team_id']}/delete-data",
            data={"confirm_team_code": "WRONGCODE"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert "delete_error" in resp.headers["location"]
        assert _conversation_exists(fixture["conv_id"])
    finally:
        _cleanup(fixture["cohort_id"])


def test_delete_team_data_route_deletes_with_correct_confirmation_code(admin_fixture):
    with _owner_conn() as owner:
        fixture = _make_cohort_with_conversation(
            owner, ends_days_ago=5, with_escalation=False, team_code="RETHTTP2"
        )
    try:
        client = TestClient(app)
        _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

        resp = client.post(
            f"/admin/teams/{fixture['team_id']}/delete-data",
            data={"confirm_team_code": "RETHTTP2"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert "deleted_conversations=1" in resp.headers["location"]
        assert not _conversation_exists(fixture["conv_id"])
    finally:
        _cleanup(fixture["cohort_id"])
