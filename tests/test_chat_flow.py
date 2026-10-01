"""Integration test for the full chat HTTP flow — team login, send a message, verify DB
state — against a live local Postgres, with the Anthropic client faked so no real API
call is made. This is the most complete check available of M5's orchestration (budget
gate, kill switch, persistence) without a live API key; the exact Anthropic SDK call
shape itself still needs manual verification with a real key.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_secret
from app.config import get_settings
from app.main import app


def _owner_conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


@pytest.fixture
def team_fixture():
    with _owner_conn() as conn:
        cohort_id = conn.execute(
            "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s) RETURNING id",
            ("chat-flow-test-cohort", "2026-10-01", "2026-11-30"),
        ).fetchone()[0]

        pin_hash = hash_secret("1234")
        team_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed, "
            "session_token_budget, budget_cap_micros) VALUES (%s, %s, %s, true, %s, %s) "
            "RETURNING id",
            (cohort_id, "CHATFLOWTEST", pin_hash, 10000, 50_000_000),
        ).fetchone()[0]

    yield {"cohort_id": cohort_id, "team_id": team_id, "team_code": "CHATFLOWTEST", "pin": "1234"}

    with _owner_conn() as conn:
        conn.execute("DELETE FROM usage_ledger WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM messages WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM conversations WHERE cohort_id = %s", (cohort_id,))
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'team' AND identifier = %s",
            ("CHATFLOWTEST",),
        )
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


class _FakeStream:
    def __init__(self, chunks: list[str], input_tokens: int, output_tokens: int):
        self._chunks = chunks
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def _gen(self):
        for chunk in self._chunks:
            yield chunk

    @property
    def text_stream(self):
        return self._gen()

    async def get_final_message(self):
        return SimpleNamespace(
            usage=SimpleNamespace(input_tokens=self._input_tokens, output_tokens=self._output_tokens),
            stop_reason="end_turn",
        )


class _FakeClient:
    def __init__(self, stream: _FakeStream):
        self.messages = SimpleNamespace(stream=lambda **kwargs: stream)


def _login(client: TestClient, team_code: str, pin: str) -> None:
    resp = client.post("/login", data={"team_code": team_code, "pin": pin}, follow_redirects=False)
    assert resp.status_code == 303, resp.text


def test_send_message_persists_and_updates_budget(team_fixture, monkeypatch):
    fake_stream = _FakeStream(["Try checking ", "your loop condition."], input_tokens=50, output_tokens=20)
    monkeypatch.setattr("app.claude_chat.get_client", lambda: _FakeClient(fake_stream))

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])

    resp = client.post("/chat/send", data={"message": "my loop never ends"})
    assert resp.status_code == 200
    assert resp.text == "Try checking your loop condition."

    with _owner_conn() as conn:
        messages = conn.execute(
            "SELECT role, content FROM messages WHERE cohort_id = %s ORDER BY created_at",
            (team_fixture["cohort_id"],),
        ).fetchall()
        assert [m[0] for m in messages] == ["user", "assistant"]
        assert messages[0][1] == "my loop never ends"
        assert messages[1][1] == "Try checking your loop condition."

        (tokens_used,) = conn.execute(
            "SELECT tokens_used FROM conversations WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert tokens_used == 70  # 50 input + 20 output

        (spent_micros,) = conn.execute(
            "SELECT spent_micros FROM teams WHERE id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert spent_micros == 50 * 2 + 20 * 10

        (ledger_count,) = conn.execute(
            "SELECT count(*) FROM usage_ledger WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert ledger_count == 1


def test_send_message_blocked_when_session_budget_exhausted(team_fixture, monkeypatch):
    called = {"value": False}

    def _fail_if_called():
        called["value"] = True
        raise AssertionError("Claude should not be called when the budget is exhausted")

    monkeypatch.setattr("app.claude_chat.get_client", _fail_if_called)

    with _owner_conn() as conn:
        conn.execute(
            "INSERT INTO conversations (cohort_id, team_id, session_label, "
            "session_token_budget, tokens_used) VALUES (%s, %s, current_date::text, 100, 100)",
            (team_fixture["cohort_id"], team_fixture["team_id"]),
        )

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])

    resp = client.post("/chat/send", data={"message": "another question"})
    assert resp.status_code == 429
    assert "budget" in resp.text.lower()
    assert not called["value"]


def test_send_message_blocked_by_kill_switch(team_fixture, monkeypatch):
    monkeypatch.setenv("PAUSE_ALL", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        _login(client, team_fixture["team_code"], team_fixture["pin"])

        resp = client.post("/chat/send", data={"message": "hello"})
        assert resp.status_code == 503
    finally:
        get_settings.cache_clear()
