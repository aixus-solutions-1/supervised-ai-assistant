"""Integration tests for choosing a custom team name in /admin, against a live local
Postgres via the real HTTP routes.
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
            ("teamnametestadmin", hash_secret(password), encrypt_totp_secret(raw_totp_secret)),
        ).fetchone()[0]

    yield {"admin_id": admin_id, "username": "teamnametestadmin", "password": password, "totp_secret": raw_totp_secret}

    with _owner_conn() as conn:
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'admin' AND identifier = %s",
            ("teamnametestadmin",),
        )
        conn.execute("DELETE FROM admins WHERE id = %s", (admin_id,))


@pytest.fixture
def cohort_fixture():
    with _owner_conn() as conn:
        cohort_id = conn.execute(
            "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s) RETURNING id",
            ("team-name-test-cohort", "2026-10-01", "2026-11-30"),
        ).fetchone()[0]

    yield {"cohort_id": cohort_id}

    with _owner_conn() as conn:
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


def test_blank_name_still_auto_generates(admin_fixture, cohort_fixture):
    client = TestClient(app)
    _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    resp = client.post(
        "/admin/teams", data={"cohort_id": str(cohort_fixture["cohort_id"]), "team_name": ""}
    )
    assert resp.status_code == 200
    assert "Team code:" in resp.text

    with _owner_conn() as conn:
        (team_code,) = conn.execute(
            "SELECT team_code FROM teams WHERE cohort_id = %s", (cohort_fixture["cohort_id"],)
        ).fetchone()
        assert team_code  # auto-generated, non-empty


def test_custom_name_is_used_as_team_code(admin_fixture, cohort_fixture):
    client = TestClient(app)
    _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    resp = client.post(
        "/admin/teams",
        data={"cohort_id": str(cohort_fixture["cohort_id"]), "team_name": "the-robots"},
    )
    assert resp.status_code == 200
    # Normalized: stripped and uppercased, matching what the student will type back.
    assert "THE-ROBOTS" in resp.text

    with _owner_conn() as conn:
        (team_code,) = conn.execute(
            "SELECT team_code FROM teams WHERE cohort_id = %s", (cohort_fixture["cohort_id"],)
        ).fetchone()
        assert team_code == "THE-ROBOTS"


def test_invalid_name_is_rejected_and_creates_nothing(admin_fixture, cohort_fixture):
    client = TestClient(app)
    _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    resp = client.post(
        "/admin/teams",
        data={"cohort_id": str(cohort_fixture["cohort_id"]), "team_name": "not valid!"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "team_name_error=invalid" in resp.headers["location"]

    with _owner_conn() as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM teams WHERE cohort_id = %s", (cohort_fixture["cohort_id"],)
        ).fetchone()
        assert count == 0


def test_duplicate_name_is_rejected_and_creates_no_second_team(admin_fixture, cohort_fixture):
    client = TestClient(app)
    _admin_login(client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    first = client.post(
        "/admin/teams", data={"cohort_id": str(cohort_fixture["cohort_id"]), "team_name": "duplicatename"}
    )
    assert first.status_code == 200

    second = client.post(
        "/admin/teams",
        data={"cohort_id": str(cohort_fixture["cohort_id"]), "team_name": "DuplicateName"},
        follow_redirects=False,
    )
    assert second.status_code == 303
    assert "team_name_error=taken" in second.headers["location"]

    with _owner_conn() as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM teams WHERE cohort_id = %s", (cohort_fixture["cohort_id"],)
        ).fetchone()
        assert count == 1
