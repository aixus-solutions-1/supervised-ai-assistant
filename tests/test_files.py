"""Integration tests for the project folder (app/routers/files.py). The real bucket and
the real vision-moderation API are both mocked — never hit the network in this suite,
same reasoning as app/claude_chat.get_client being faked throughout tests/test_chat_flow.py.
"""

from __future__ import annotations

import io
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_secret
from app.main import app
from app.moderation import ImagePrecheckResult


def _owner_conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


@pytest.fixture
def team_fixture():
    with _owner_conn() as conn:
        cohort_id = conn.execute(
            "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s) RETURNING id",
            ("files-test-cohort", "2026-10-01", "2026-11-30"),
        ).fetchone()[0]
        team_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed) "
            "VALUES (%s, %s, %s, true) RETURNING id",
            (cohort_id, "FILESTEST01", hash_secret("1234")),
        ).fetchone()[0]
        other_team_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed) "
            "VALUES (%s, %s, %s, true) RETURNING id",
            (cohort_id, "FILESTEST02", hash_secret("5678")),
        ).fetchone()[0]

    yield {
        "cohort_id": cohort_id,
        "team_id": team_id,
        "team_code": "FILESTEST01",
        "pin": "1234",
        "other_team_code": "FILESTEST02",
        "other_pin": "5678",
    }

    with _owner_conn() as conn:
        conn.execute("DELETE FROM team_files WHERE cohort_id = %s", (cohort_id,))
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'team' AND identifier IN (%s, %s)",
            ("FILESTEST01", "FILESTEST02"),
        )
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


def _login(client: TestClient, team_code: str, pin: str) -> None:
    resp = client.post("/login", data={"team_code": team_code, "pin": pin}, follow_redirects=False)
    assert resp.status_code == 303, resp.text


async def _fake_upload_bytes(storage_key, data, content_type):
    pass


async def _fake_download_bytes(storage_key):
    return b"fake file bytes"


def test_image_upload_succeeds_when_precheck_passes(team_fixture, monkeypatch):
    monkeypatch.setattr(
        "app.routers.files.precheck_image",
        lambda data, media_type: _async_result(ImagePrecheckResult("none", "none")),
    )
    monkeypatch.setattr("app.routers.files.upload_bytes", _fake_upload_bytes)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])

    resp = client.post(
        "/files/upload",
        files={"file": ("mockup.png", io.BytesIO(b"fake png bytes"), "image/png")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/files"

    with _owner_conn() as conn:
        row = conn.execute(
            "SELECT filename, kind, moderation_flag FROM team_files WHERE team_id = %s",
            (team_fixture["team_id"],),
        ).fetchone()
        assert row == ("mockup.png", "image", False)


def test_flagged_image_is_rejected_and_never_stored(team_fixture, monkeypatch):
    monkeypatch.setattr(
        "app.routers.files.precheck_image",
        lambda data, media_type: _async_result(ImagePrecheckResult("none", "mature_content")),
    )
    upload_called = {"value": False}

    async def _should_not_be_called(storage_key, data, content_type):
        upload_called["value"] = True

    monkeypatch.setattr("app.routers.files.upload_bytes", _should_not_be_called)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])

    resp = client.post(
        "/files/upload",
        files={"file": ("bad.png", io.BytesIO(b"fake png bytes"), "image/png")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "upload_error=rejected" in resp.headers["location"]
    assert not upload_called["value"]

    with _owner_conn() as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM team_files WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert count == 0


def test_oversized_file_is_rejected(team_fixture, monkeypatch):
    monkeypatch.setattr("app.routers.files.MAX_FILE_SIZE_BYTES", 10)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])

    resp = client.post(
        "/files/upload",
        files={"file": ("big.txt", io.BytesIO(b"this is more than ten bytes"), "text/plain")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "upload_error=size" in resp.headers["location"]


def test_unsupported_content_type_is_rejected(team_fixture):
    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])

    resp = client.post(
        "/files/upload",
        files={"file": ("script.exe", io.BytesIO(b"whatever"), "application/octet-stream")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "upload_error=type" in resp.headers["location"]


def test_document_upload_does_not_call_image_precheck(team_fixture, monkeypatch):
    precheck_called = {"value": False}

    def _should_not_be_called(data, media_type):
        precheck_called["value"] = True
        return _async_result(ImagePrecheckResult("none", "none"))

    monkeypatch.setattr("app.routers.files.precheck_image", _should_not_be_called)
    monkeypatch.setattr("app.routers.files.upload_bytes", _fake_upload_bytes)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])

    resp = client.post(
        "/files/upload",
        files={"file": ("notes.txt", io.BytesIO(b"instructions for the project"), "text/plain")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert not precheck_called["value"]

    with _owner_conn() as conn:
        (kind,) = conn.execute(
            "SELECT kind FROM team_files WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert kind == "document"


def test_download_requires_ownership(team_fixture, monkeypatch):
    monkeypatch.setattr(
        "app.routers.files.precheck_image",
        lambda data, media_type: _async_result(ImagePrecheckResult("none", "none")),
    )
    monkeypatch.setattr("app.routers.files.upload_bytes", _fake_upload_bytes)
    monkeypatch.setattr("app.routers.files.download_bytes", _fake_download_bytes)

    owner_client = TestClient(app)
    _login(owner_client, team_fixture["team_code"], team_fixture["pin"])
    owner_client.post(
        "/files/upload",
        files={"file": ("mockup.png", io.BytesIO(b"fake png bytes"), "image/png")},
    )

    with _owner_conn() as conn:
        (file_id,) = conn.execute(
            "SELECT id FROM team_files WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()

    own_download = owner_client.get(f"/files/{file_id}/download")
    assert own_download.status_code == 200
    assert own_download.content == b"fake file bytes"

    other_client = TestClient(app)
    _login(other_client, team_fixture["other_team_code"], team_fixture["other_pin"])
    other_download = other_client.get(f"/files/{file_id}/download")
    assert other_download.status_code == 404


async def _async_result(value):
    return value
