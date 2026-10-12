"""Integration tests for the M6 two-tier budget: the graduated warning threshold in the
chat response, and the admin "add budget" action actually unblocking a team that hit its
session limit.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import psycopg
import pyotp
import pytest
from fastapi.testclient import TestClient

from app.auth import encrypt_totp_secret, hash_secret
from app.main import app


def _owner_conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


@pytest.fixture
def team_fixture():
    with _owner_conn() as conn:
        cohort_id = conn.execute(
            "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s) RETURNING id",
            ("budget-test-cohort", "2026-10-01", "2026-11-30"),
        ).fetchone()[0]
        team_id = conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash, consent_confirmed, "
            "budget_cap_micros) VALUES (%s, %s, %s, true, %s) RETURNING id",
            (cohort_id, "BUDGETTEST01", hash_secret("1234"), 50_000_000),
        ).fetchone()[0]

    yield {"cohort_id": cohort_id, "team_id": team_id, "team_code": "BUDGETTEST01", "pin": "1234"}

    with _owner_conn() as conn:
        conn.execute("DELETE FROM budget_overrides WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM team_daily_budgets WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM usage_ledger WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM messages WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM conversations WHERE cohort_id = %s", (cohort_id,))
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'team' AND identifier = %s",
            ("BUDGETTEST01",),
        )
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


@pytest.fixture
def admin_fixture():
    raw_totp_secret = pyotp.random_base32()
    password = "TestAdminPass123!"
    with _owner_conn() as conn:
        admin_id = conn.execute(
            "INSERT INTO admins (username, password_hash, totp_secret) VALUES (%s, %s, %s) RETURNING id",
            ("budgettestadmin", hash_secret(password), encrypt_totp_secret(raw_totp_secret)),
        ).fetchone()[0]

    yield {"admin_id": admin_id, "username": "budgettestadmin", "password": password, "totp_secret": raw_totp_secret}

    with _owner_conn() as conn:
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'admin' AND identifier = %s",
            ("budgettestadmin",),
        )
        # budget_overrides references admin_id — must go before the admin row, regardless
        # of whether team_fixture's own teardown (which also deletes budget_overrides, by
        # cohort_id) has already run.
        conn.execute("DELETE FROM budget_overrides WHERE admin_id = %s", (admin_id,))
        conn.execute("DELETE FROM admins WHERE id = %s", (admin_id,))


class _FakeTextBlock:
    type = "text"

    def __init__(self, text: str):
        self.text = text


def _json_response(payload, input_tokens, output_tokens):
    import json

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


class _ScriptedClient:
    def __init__(self, precheck_response, main_response, postcheck_response):
        self._precheck = precheck_response
        self._main = main_response
        self._postcheck = postcheck_response
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kwargs):
        system = kwargs.get("system", "")
        if "prompting-coach" in system:
            return self._precheck
        if "safety classifier for an AI assistant's replies" in system:
            return self._postcheck
        return self._main


def _clean_scripted_client(precheck_tokens, main_tokens, postcheck_tokens, reply_text="ok"):
    return _ScriptedClient(
        precheck_response=_json_response(
            {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None},
            *precheck_tokens,
        ),
        main_response=_text_response(reply_text, *main_tokens),
        postcheck_response=_json_response({"safety_category": "none"}, *postcheck_tokens),
    )


def _patch_client(monkeypatch, client):
    monkeypatch.setattr("app.claude_chat.get_client", lambda: client)
    monkeypatch.setattr("app.moderation.get_client", lambda: client)


def _team_login(client: TestClient, team_code: str, pin: str) -> None:
    resp = client.post("/login", data={"team_code": team_code, "pin": pin}, follow_redirects=False)
    assert resp.status_code == 303, resp.text


def _default_conversation_id(client: TestClient) -> str:
    resp = client.get("/chat", follow_redirects=False)
    assert resp.status_code == 303, resp.text
    return resp.headers["location"].rsplit("/", 1)[-1]


def _admin_login(client: TestClient, username: str, password: str, totp_secret: str) -> None:
    code = pyotp.TOTP(totp_secret).now()
    resp = client.post(
        "/admin/login",
        data={"username": username, "password": password, "totp_code": code},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text


def test_response_reports_warning_status_above_threshold(team_fixture, monkeypatch):
    with _owner_conn() as conn:
        conn.execute(
            "INSERT INTO team_daily_budgets (cohort_id, team_id, usage_date, "
            "session_token_budget, tokens_used) VALUES (%s, %s, current_date, 100, 70)",
            (team_fixture["cohort_id"], team_fixture["team_id"]),
        )

    # Adds 5 + 2 + 2 = 9 tokens -> 70 + 9 = 79 / 100 = 0.79, above the 0.75 threshold.
    scripted = _clean_scripted_client(precheck_tokens=(2, 3), main_tokens=(1, 1), postcheck_tokens=(1, 1))
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _team_login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "another question"})
    body = resp.json()
    assert body["tokens_used"] == 79
    assert body["session_token_budget"] == 100
    assert body["budget_status"] == "warning"


def test_response_reports_ok_status_below_threshold(team_fixture, monkeypatch):
    with _owner_conn() as conn:
        conn.execute(
            "INSERT INTO team_daily_budgets (cohort_id, team_id, usage_date, "
            "session_token_budget, tokens_used) VALUES (%s, %s, current_date, 1000, 0)",
            (team_fixture["cohort_id"], team_fixture["team_id"]),
        )

    scripted = _clean_scripted_client(precheck_tokens=(2, 3), main_tokens=(1, 1), postcheck_tokens=(1, 1))
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _team_login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "a question"})
    body = resp.json()
    assert body["budget_status"] == "ok"


def test_admin_add_budget_unblocks_an_exhausted_team(team_fixture, admin_fixture, monkeypatch):
    with _owner_conn() as conn:
        conn.execute(
            "INSERT INTO team_daily_budgets (cohort_id, team_id, usage_date, "
            "session_token_budget, tokens_used) VALUES (%s, %s, current_date, 100, 100)",
            (team_fixture["cohort_id"], team_fixture["team_id"]),
        )

    scripted = _clean_scripted_client(precheck_tokens=(2, 3), main_tokens=(1, 1), postcheck_tokens=(1, 1))
    _patch_client(monkeypatch, scripted)

    team_client = TestClient(app)
    _team_login(team_client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(team_client)

    blocked_resp = team_client.post(f"/chat/{conv_id}/send", data={"message": "another question"})
    assert blocked_resp.status_code == 429

    admin_client = TestClient(app)
    _admin_login(admin_client, admin_fixture["username"], admin_fixture["password"], admin_fixture["totp_secret"])

    override_resp = admin_client.post(
        f"/admin/teams/{team_fixture['team_id']}/add-budget",
        data={"tokens": "500", "reason": "needed more for debugging"},
        follow_redirects=False,
    )
    assert override_resp.status_code == 303

    with _owner_conn() as conn:
        (session_token_budget,) = conn.execute(
            "SELECT session_token_budget FROM team_daily_budgets WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert session_token_budget == 600  # 100 + 500

        (tokens_added, reason, admin_id) = conn.execute(
            "SELECT tokens_added, reason, admin_id FROM budget_overrides WHERE team_id = %s",
            (team_fixture["team_id"],),
        ).fetchone()
        assert tokens_added == 500
        assert reason == "needed more for debugging"
        assert str(admin_id) == str(admin_fixture["admin_id"])

    unblocked_resp = team_client.post(f"/chat/{conv_id}/send", data={"message": "another question"})
    assert unblocked_resp.status_code == 200
