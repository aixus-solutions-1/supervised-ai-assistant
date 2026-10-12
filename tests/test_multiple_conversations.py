"""Integration tests for M11: multiple named chat threads per team, sharing one daily
token budget — see migrations/0010_multiple_conversations.sql and app/conversations.py.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_secret
from app.main import app


def _owner_conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


@pytest.fixture
def team_fixture():
    with _owner_conn() as conn:
        cohort_id = conn.execute(
            "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s) RETURNING id",
            ("multi-chat-test-cohort", "2026-10-01", "2026-11-30"),
        ).fetchone()[0]
        team_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed, "
            "session_token_budget, budget_cap_micros) VALUES (%s, %s, %s, true, %s, %s) "
            "RETURNING id",
            (cohort_id, "MULTICHATTEST", hash_secret("1234"), 10000, 50_000_000),
        ).fetchone()[0]
        other_team_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed, "
            "session_token_budget, budget_cap_micros) VALUES (%s, %s, %s, true, %s, %s) "
            "RETURNING id",
            (cohort_id, "MULTICHATTEST2", hash_secret("5678"), 10000, 50_000_000),
        ).fetchone()[0]

    yield {
        "cohort_id": cohort_id,
        "team_id": team_id,
        "team_code": "MULTICHATTEST",
        "pin": "1234",
        "other_team_code": "MULTICHATTEST2",
        "other_pin": "5678",
    }

    with _owner_conn() as conn:
        conn.execute("DELETE FROM budget_overrides WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM team_daily_budgets WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM usage_ledger WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM messages WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM conversations WHERE cohort_id = %s", (cohort_id,))
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'team' AND identifier IN (%s, %s)",
            ("MULTICHATTEST", "MULTICHATTEST2"),
        )
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


class _FakeTextBlock:
    type = "text"

    def __init__(self, text: str):
        self.text = text


def _json_response(payload: dict, input_tokens: int = 2, output_tokens: int = 2):
    return SimpleNamespace(
        content=[_FakeTextBlock(json.dumps(payload))],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def _text_response(text: str, input_tokens: int = 10, output_tokens: int = 10):
    return SimpleNamespace(
        content=[_FakeTextBlock(text)],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
        stop_reason="end_turn",
    )


class _ScriptedClient:
    def __init__(self):
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kwargs):
        system = kwargs.get("system", "")
        if "prompting-coach" in system:
            return _json_response(
                {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None}
            )
        if "safety classifier for an AI assistant's replies" in system:
            return _json_response({"safety_category": "none"})
        return _text_response("a reply")


def _patch_client(monkeypatch):
    monkeypatch.setattr("app.claude_chat.get_client", lambda: _ScriptedClient())
    monkeypatch.setattr("app.moderation.get_client", lambda: _ScriptedClient())


def _login(client: TestClient, team_code: str, pin: str) -> None:
    resp = client.post("/login", data={"team_code": team_code, "pin": pin}, follow_redirects=False)
    assert resp.status_code == 303, resp.text


def _default_conversation_id(client: TestClient) -> str:
    resp = client.get("/chat", follow_redirects=False)
    assert resp.status_code == 303, resp.text
    return resp.headers["location"].rsplit("/", 1)[-1]


def test_new_chat_creates_a_distinct_thread(team_fixture):
    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    first_id = _default_conversation_id(client)

    resp = client.post("/chat/new", data={"title": "Pitch feedback"}, follow_redirects=False)
    assert resp.status_code == 303
    second_id = resp.headers["location"].rsplit("/", 1)[-1]

    assert second_id != first_id

    page = client.get(f"/chat/{second_id}")
    assert page.status_code == 200
    assert "Pitch feedback" in page.text


def test_chat_menu_lists_every_thread(team_fixture):
    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    first_id = _default_conversation_id(client)
    client.post("/chat/new", data={"title": "Second topic"}, follow_redirects=False)

    page = client.get(f"/chat/{first_id}")
    assert "Second topic" in page.text


def test_chat_menu_marks_the_currently_open_thread(team_fixture):
    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    first_id = _default_conversation_id(client)
    new_chat_resp = client.post("/chat/new", data={"title": "Other thread"}, follow_redirects=False)
    second_id = new_chat_resp.headers["location"].rsplit("/", 1)[-1]

    # Regression test: conversation ids from the DB are UUID objects, the route param is
    # a plain string — comparing them with `==` without str() is always False.
    page = client.get(f"/chat/{second_id}")
    assert '<li class="current">' in page.text
    assert "<strong>Other thread</strong>" in page.text

    other_page = client.get(f"/chat/{first_id}")
    assert "<strong>Other thread</strong>" not in other_page.text


def test_budget_is_shared_across_two_chats_the_same_day(team_fixture, monkeypatch):
    _patch_client(monkeypatch)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    first_id = _default_conversation_id(client)

    first_send = client.post(f"/chat/{first_id}/send", data={"message": "question in chat one"})
    assert first_send.status_code == 200
    tokens_after_first = first_send.json()["tokens_used"]
    assert tokens_after_first > 0

    new_chat_resp = client.post("/chat/new", data={"title": "Chat two"}, follow_redirects=False)
    second_id = new_chat_resp.headers["location"].rsplit("/", 1)[-1]

    # The per-team send cooldown (app/routers/chat.py's MIN_SECONDS_BETWEEN_MESSAGES) is
    # correctly team-wide, not per-thread — backdate past it rather than sleeping, same
    # trick as tests/test_hardening.py.
    with _owner_conn() as conn:
        conn.execute(
            "UPDATE messages SET created_at = created_at - interval '10 seconds' "
            "WHERE team_id = %s AND role = 'user'",
            (team_fixture["team_id"],),
        )

    second_send = client.post(f"/chat/{second_id}/send", data={"message": "question in chat two"})
    assert second_send.status_code == 200
    tokens_after_second = second_send.json()["tokens_used"]

    # The second chat's reported usage picks up where the first left off — one shared
    # pool, not a fresh budget for the new thread.
    assert tokens_after_second > tokens_after_first

    with _owner_conn() as conn:
        (shared_tokens_used,) = conn.execute(
            "SELECT tokens_used FROM team_daily_budgets WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert shared_tokens_used == tokens_after_second

        # Each thread also keeps its own (informational-only) per-thread count.
        per_thread = conn.execute(
            "SELECT tokens_used FROM conversations WHERE team_id = %s ORDER BY started_at", (team_fixture["team_id"],)
        ).fetchall()
        assert len(per_thread) == 2
        assert per_thread[0][0] == tokens_after_first
        assert per_thread[1][0] == tokens_after_second - tokens_after_first


def test_student_can_rename_a_chat(team_fixture):
    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/rename", data={"title": "Renamed topic"}, follow_redirects=False)
    assert resp.status_code == 303

    page = client.get(f"/chat/{conv_id}")
    assert "Renamed topic" in page.text

    with _owner_conn() as conn:
        (title,) = conn.execute("SELECT title FROM conversations WHERE id = %s", (conv_id,)).fetchone()
        assert title == "Renamed topic"


def test_team_cannot_rename_another_teams_chat(team_fixture):
    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    own_id = _default_conversation_id(client)

    other_client = TestClient(app)
    _login(other_client, team_fixture["other_team_code"], team_fixture["other_pin"])

    resp = other_client.post(f"/chat/{own_id}/rename", data={"title": "Hijacked"}, follow_redirects=False)
    assert resp.status_code == 404

    with _owner_conn() as conn:
        (title,) = conn.execute("SELECT title FROM conversations WHERE id = %s", (own_id,)).fetchone()
        assert title != "Hijacked"


def test_team_cannot_open_another_teams_chat(team_fixture):
    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    own_id = _default_conversation_id(client)

    other_client = TestClient(app)
    _login(other_client, team_fixture["other_team_code"], team_fixture["other_pin"])

    resp = other_client.get(f"/chat/{own_id}")
    assert resp.status_code == 404


def test_default_chat_is_the_most_recently_active_thread(team_fixture, monkeypatch):
    _patch_client(monkeypatch)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    first_id = _default_conversation_id(client)

    new_chat_resp = client.post("/chat/new", data={"title": "Newer chat"}, follow_redirects=False)
    second_id = new_chat_resp.headers["location"].rsplit("/", 1)[-1]

    # Go back and send a message in the *first* thread — it's now the most recently
    # active one, so plain /chat should return to it, not the more-recently-created one.
    client.post(f"/chat/{first_id}/send", data={"message": "back to the first topic"})

    assert _default_conversation_id(client) == first_id
    assert second_id != first_id
