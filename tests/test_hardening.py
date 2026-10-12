"""M10 hardening tests: the per-send rate limit (independent of the token budget) and
graceful degradation when the live Anthropic call itself fails.
"""

from __future__ import annotations

import datetime
import json
import os
from types import SimpleNamespace

import anthropic
import httpx2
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
            ("hardening-test-cohort", "2026-10-01", "2026-11-30"),
        ).fetchone()[0]
        team_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed, "
            "budget_cap_micros) VALUES (%s, %s, %s, true, %s) RETURNING id",
            (cohort_id, "HARDENTEST1", hash_secret("1234"), 50_000_000),
        ).fetchone()[0]

    yield {"cohort_id": cohort_id, "team_id": team_id, "team_code": "HARDENTEST1", "pin": "1234"}

    with _owner_conn() as conn:
        conn.execute("DELETE FROM budget_overrides WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM team_daily_budgets WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM usage_ledger WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM messages WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM conversations WHERE cohort_id = %s", (cohort_id,))
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'team' AND identifier = %s",
            ("HARDENTEST1",),
        )
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


class _FakeTextBlock:
    type = "text"

    def __init__(self, text: str):
        self.text = text


def _json_response(payload, input_tokens, output_tokens):
    return SimpleNamespace(
        content=[_FakeTextBlock(json.dumps(payload))],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def _text_response(text, input_tokens, output_tokens):
    return SimpleNamespace(
        content=[_FakeTextBlock(text)],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
        stop_reason="end_turn",
    )


_CLEAN_PRECHECK = {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None}


class _ScriptedClient:
    def __init__(self, main_raises: bool = False, main_raises_non_api_error: bool = False):
        self._main_raises = main_raises
        self._main_raises_non_api_error = main_raises_non_api_error
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kwargs):
        system = kwargs.get("system", "")
        if "prompting-coach" in system:
            return _json_response(_CLEAN_PRECHECK, 2, 3)
        if "safety classifier for an AI assistant's replies" in system:
            return _json_response({"safety_category": "none"}, 1, 1)
        if self._main_raises:
            raise anthropic.APIConnectionError(
                request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
            )
        if self._main_raises_non_api_error:
            # Reproduces the real failure the browser dry run caught: an empty/missing
            # API key makes the SDK raise a bare TypeError during header validation, not
            # an anthropic.APIError subclass — see app/routers/chat.py's except clause.
            raise TypeError(
                "Could not resolve authentication method. Expected one of api_key, "
                "auth_token, or credentials to be set."
            )
        return _text_response("a reply", 1, 1)


def _patch_client(monkeypatch, client):
    monkeypatch.setattr("app.claude_chat.get_client", lambda: client)
    monkeypatch.setattr("app.moderation.get_client", lambda: client)


def _login(client: TestClient, team_code: str, pin: str) -> None:
    resp = client.post("/login", data={"team_code": team_code, "pin": pin}, follow_redirects=False)
    assert resp.status_code == 303, resp.text


def _default_conversation_id(client: TestClient) -> str:
    resp = client.get("/chat", follow_redirects=False)
    assert resp.status_code == 303, resp.text
    return resp.headers["location"].rsplit("/", 1)[-1]


def test_second_rapid_message_is_rate_limited(team_fixture, monkeypatch):
    _patch_client(monkeypatch, _ScriptedClient())

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    first = client.post(f"/chat/{conv_id}/send", data={"message": "first question"})
    assert first.status_code == 200

    second = client.post(f"/chat/{conv_id}/send", data={"message": "second question, right away"})
    assert second.status_code == 429
    assert "moment" in second.json()["reply"].lower()


def test_message_allowed_after_cooldown_elapses(team_fixture, monkeypatch):
    _patch_client(monkeypatch, _ScriptedClient())

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    first = client.post(f"/chat/{conv_id}/send", data={"message": "first question"})
    assert first.status_code == 200

    # Backdate the just-sent message past the cooldown window instead of sleeping.
    with _owner_conn() as conn:
        conn.execute(
            "UPDATE messages SET created_at = created_at - interval '10 seconds' "
            "WHERE team_id = %s AND role = 'user'",
            (team_fixture["team_id"],),
        )

    second = client.post(f"/chat/{conv_id}/send", data={"message": "second question, later"})
    assert second.status_code == 200


def test_anthropic_failure_degrades_to_friendly_message(team_fixture, monkeypatch):
    _patch_client(monkeypatch, _ScriptedClient(main_raises=True))

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "a question"})
    assert resp.status_code == 502
    body = resp.json()
    assert "try again" in body["reply"].lower()
    assert body["blocked"] is True

    with _owner_conn() as conn:
        roles = conn.execute(
            "SELECT role FROM messages WHERE cohort_id = %s ORDER BY created_at",
            (team_fixture["cohort_id"],),
        ).fetchall()
        # The user's message (and its precheck) is still persisted even though no
        # assistant reply exists — there's nothing to silently lose here.
        assert [r[0] for r in roles] == ["user"]


def test_non_api_error_during_reply_also_degrades_gracefully(team_fixture, monkeypatch):
    """Locks in the broadened catch found by the browser dry run: a missing/invalid API
    key makes the real SDK raise a bare TypeError, not an anthropic.APIError — this must
    still degrade to the friendly message, not a raw 500.
    """
    _patch_client(monkeypatch, _ScriptedClient(main_raises_non_api_error=True))

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "a question"})
    assert resp.status_code == 502
    assert "try again" in resp.json()["reply"].lower()
