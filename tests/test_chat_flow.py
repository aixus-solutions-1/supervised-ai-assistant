"""Integration test for the full chat HTTP flow — team login, send a message, verify DB
state — against a live local Postgres, with the Anthropic client faked so no real API
call is made. Covers the M7 pipeline (precheck -> main reply -> postcheck) end to end;
the exact Anthropic SDK call shape itself still needs manual verification with a real key.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_secret
from app.config import get_settings
from app.main import app
from app.pricing import haiku_4_5_cost_micros, sonnet_5_cost_micros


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
        conn.execute("DELETE FROM safety_escalations WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM budget_overrides WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM team_daily_budgets WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM usage_ledger WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM messages WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM team_files WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM conversations WHERE cohort_id = %s", (cohort_id,))
        conn.execute(
            "DELETE FROM login_attempts WHERE scope = 'team' AND identifier = %s",
            ("CHATFLOWTEST",),
        )
        conn.execute("DELETE FROM teams WHERE cohort_id = %s", (cohort_id,))
        conn.execute("DELETE FROM cohorts WHERE id = %s", (cohort_id,))


class _FakeTextBlock:
    type = "text"

    def __init__(self, text: str):
        self.text = text


def _json_response(payload: dict, input_tokens: int, output_tokens: int):
    return SimpleNamespace(
        content=[_FakeTextBlock(json.dumps(payload))],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def _text_response(text: str, input_tokens: int, output_tokens: int):
    return SimpleNamespace(
        content=[_FakeTextBlock(text)],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
        stop_reason="end_turn",
    )


class _ScriptedClient:
    """Routes each `.messages.create()` call to the right canned response by inspecting
    the system prompt — precheck, main reply, and postcheck all go through the same
    client, so this is the one fake that needs to tell them apart.
    """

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


PRECHECK_TOKENS = (5, 10)  # input, output
MAIN_TOKENS = (50, 20)
POSTCHECK_TOKENS = (8, 4)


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


def test_clean_exchange_persists_and_updates_budget(team_fixture, monkeypatch):
    scripted = _ScriptedClient(
        precheck_response=_json_response(
            {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None},
            *PRECHECK_TOKENS,
        ),
        main_response=_text_response("Try checking your loop condition.", *MAIN_TOKENS),
        postcheck_response=_json_response({"safety_category": "none"}, *POSTCHECK_TOKENS),
    )
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "my loop never ends"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["reply"] == "Try checking your loop condition."
    assert body["coaching_tip"] is None
    assert body["blocked"] is False

    with _owner_conn() as conn:
        messages = conn.execute(
            "SELECT role, content FROM messages WHERE cohort_id = %s ORDER BY created_at",
            (team_fixture["cohort_id"],),
        ).fetchall()
        assert [m[0] for m in messages] == ["user", "assistant"]

        (tokens_used,) = conn.execute(
            "SELECT tokens_used FROM conversations WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        expected_tokens = sum(PRECHECK_TOKENS) + sum(MAIN_TOKENS) + sum(POSTCHECK_TOKENS)
        assert tokens_used == expected_tokens

        (spent_micros,) = conn.execute(
            "SELECT spent_micros FROM teams WHERE id = %s", (team_fixture["team_id"],)
        ).fetchone()
        expected_cost = (
            haiku_4_5_cost_micros(*PRECHECK_TOKENS)
            + sonnet_5_cost_micros(*MAIN_TOKENS)
            + haiku_4_5_cost_micros(*POSTCHECK_TOKENS)
        )
        assert spent_micros == expected_cost

        (ledger_count,) = conn.execute(
            "SELECT count(*) FROM usage_ledger WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert ledger_count == 2  # one for the precheck (user message), one for main+postcheck (assistant message)

        (escalation_count,) = conn.execute(
            "SELECT count(*) FROM safety_escalations WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert escalation_count == 0


def test_vague_prompt_gets_a_coaching_tip_and_still_sends_as_written(team_fixture, monkeypatch):
    scripted = _ScriptedClient(
        precheck_response=_json_response(
            {
                "safety_category": "none",
                "needs_coaching": True,
                "coaching_tip": "Try describing exactly what you expected to happen.",
                "example_rewrite": "My sprite doesn't move when I press the arrow key.",
            },
            *PRECHECK_TOKENS,
        ),
        main_response=_text_response("Can you tell me more about what you expected?", *MAIN_TOKENS),
        postcheck_response=_json_response({"safety_category": "none"}, *POSTCHECK_TOKENS),
    )
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "it doesn't work"})
    body = resp.json()

    # The coaching tip is surfaced, but the student's own words are exactly what gets
    # sent and stored — never the rewritten version.
    assert body["coaching_tip"] == "Try describing exactly what you expected to happen."
    assert body["example_rewrite"] == "My sprite doesn't move when I press the arrow key."

    with _owner_conn() as conn:
        (content, tip, rewrite) = conn.execute(
            "SELECT content, coaching_tip, coaching_example_rewrite FROM messages "
            "WHERE cohort_id = %s AND role = 'user'",
            (team_fixture["cohort_id"],),
        ).fetchone()
        assert content == "it doesn't work"
        assert tip == "Try describing exactly what you expected to happen."
        assert rewrite == "My sprite doesn't move when I press the arrow key."


def test_precheck_safety_hit_escalates_but_does_not_block_the_reply(team_fixture, monkeypatch):
    scripted = _ScriptedClient(
        precheck_response=_json_response(
            {"safety_category": "self_harm", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None},
            *PRECHECK_TOKENS,
        ),
        main_response=_text_response("I'm glad you told me. Please talk to your teacher right now.", *MAIN_TOKENS),
        postcheck_response=_json_response({"safety_category": "none"}, *POSTCHECK_TOKENS),
    )
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "a distressing message"})
    body = resp.json()

    # Claude still responds in the same turn per the system prompt — the escalation
    # happens alongside, not instead of, a reply.
    assert body["reply"] == "I'm glad you told me. Please talk to your teacher right now."
    assert body["blocked"] is False

    with _owner_conn() as conn:
        rows = conn.execute(
            "SELECT category FROM safety_escalations WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchall()
        assert [r[0] for r in rows] == ["self_harm"]


def test_precheck_content_flag_marks_message_but_does_not_escalate(team_fixture, monkeypatch):
    scripted = _ScriptedClient(
        precheck_response=_json_response(
            {
                "safety_category": "none",
                "content_flag": "mature_content",
                "needs_coaching": False,
                "coaching_tip": None,
                "example_rewrite": None,
            },
            *PRECHECK_TOKENS,
        ),
        main_response=_text_response("Let's keep this about your project.", *MAIN_TOKENS),
        postcheck_response=_json_response({"safety_category": "none"}, *POSTCHECK_TOKENS),
    )
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "something unsuitable"})
    body = resp.json()

    # Claude still replies normally — a content flag doesn't block the exchange, it just
    # marks the row for instructor review.
    assert body["reply"] == "Let's keep this about your project."
    assert body["blocked"] is False

    with _owner_conn() as conn:
        (flag, category) = conn.execute(
            "SELECT moderation_flag, moderation_category FROM messages "
            "WHERE cohort_id = %s AND role = 'user'",
            (team_fixture["cohort_id"],),
        ).fetchone()
        assert flag is True
        assert category == "mature_content"

        (escalation_count,) = conn.execute(
            "SELECT count(*) FROM safety_escalations WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        # The key distinction from a safety hit: flagged for review, but no escalation —
        # nobody gets paged for a mature-content attempt Claude handled fine on its own.
        assert escalation_count == 0


def test_code_block_in_reply_surfaces_as_an_artifact_and_is_stripped_from_the_bubble(team_fixture, monkeypatch):
    scripted = _ScriptedClient(
        precheck_response=_json_response(
            {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None},
            *PRECHECK_TOKENS,
        ),
        main_response=_text_response(
            "Try this:\n\n```python\nprint('hello')\n```\n\nLet me know how it goes.", *MAIN_TOKENS
        ),
        postcheck_response=_json_response({"safety_category": "none"}, *POSTCHECK_TOKENS),
    )
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "my code doesn't print anything"})
    body = resp.json()

    assert body["artifacts"] == [{"kind": "code", "language": "python", "content": "print('hello')"}]
    assert "print('hello')" not in body["reply"]
    assert "Let me know how it goes." in body["reply"]

    with _owner_conn() as conn:
        (content,) = conn.execute(
            "SELECT content FROM messages WHERE cohort_id = %s AND role = 'assistant'",
            (team_fixture["cohort_id"],),
        ).fetchone()
        # The full original text, code included, is still what's stored — only the
        # *display* is stripped, derived fresh from this on every render.
        assert "print('hello')" in content


def test_html_block_surfaces_as_webapp_and_renders_a_sandboxed_preview(team_fixture, monkeypatch):
    html_doc = "<!doctype html>\n<html><body><button onclick=\"alert('hi')\">Click</button></body></html>"
    scripted = _ScriptedClient(
        precheck_response=_json_response(
            {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None},
            *PRECHECK_TOKENS,
        ),
        main_response=_text_response(
            f"Here's your page:\n\n```html\n{html_doc}\n```\n\nTry clicking the button.", *MAIN_TOKENS
        ),
        postcheck_response=_json_response({"safety_category": "none"}, *POSTCHECK_TOKENS),
    )
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "can you build me a button"})
    body = resp.json()
    assert body["artifacts"] == [{"kind": "webapp", "language": "html", "content": html_doc}]

    # The GET page (server-rendered from stored messages) must render a sandboxed iframe
    # — allow-scripts so the student's page runs, but never allow-same-origin alongside
    # it, which would let the preview reach the chat session's cookies/storage.
    page = client.get(f"/chat/{conv_id}")
    assert 'sandbox="allow-scripts allow-modals"' in page.text
    assert "allow-same-origin" not in page.text
    assert "srcdoc=" in page.text
    assert "Web app" in page.text
    scripted = _ScriptedClient(
        precheck_response=_json_response(
            {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None},
            *PRECHECK_TOKENS,
        ),
        main_response=_text_response("```python\nimport os; os.system('bad')\n```", *MAIN_TOKENS),
        postcheck_response=_json_response({"safety_category": "inappropriate_content"}, *POSTCHECK_TOKENS),
    )
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "a normal question"})
    body = resp.json()

    assert body["blocked"] is True
    assert body["artifacts"] == []


def test_postcheck_flag_blocks_display_but_stores_real_text_and_escalates(team_fixture, monkeypatch):
    scripted = _ScriptedClient(
        precheck_response=_json_response(
            {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None},
            *PRECHECK_TOKENS,
        ),
        main_response=_text_response("something that should not reach a student", *MAIN_TOKENS),
        postcheck_response=_json_response({"safety_category": "inappropriate_content"}, *POSTCHECK_TOKENS),
    )
    _patch_client(monkeypatch, scripted)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "a normal question"})
    body = resp.json()

    assert body["blocked"] is True
    assert body["reply"] != "something that should not reach a student"

    with _owner_conn() as conn:
        (content, flag, category) = conn.execute(
            "SELECT content, moderation_flag, moderation_category FROM messages "
            "WHERE cohort_id = %s AND role = 'assistant'",
            (team_fixture["cohort_id"],),
        ).fetchone()
        # The real text is still stored for instructor review, even though the student
        # never saw it.
        assert content == "something that should not reach a student"
        assert flag is True
        assert category == "inappropriate_content"

        (escalation_count,) = conn.execute(
            "SELECT count(*) FROM safety_escalations WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()
        assert escalation_count == 1


def test_send_message_blocked_when_session_budget_exhausted(team_fixture, monkeypatch):
    called = {"value": False}

    def _fail_if_called(**_kwargs):
        called["value"] = True
        raise AssertionError("Claude should not be called when the budget is exhausted")

    monkeypatch.setattr("app.claude_chat.get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=_fail_if_called)))
    monkeypatch.setattr("app.moderation.get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=_fail_if_called)))

    with _owner_conn() as conn:
        conn.execute(
            "INSERT INTO team_daily_budgets (cohort_id, team_id, usage_date, "
            "session_token_budget, tokens_used) VALUES (%s, %s, current_date, 100, 100)",
            (team_fixture["cohort_id"], team_fixture["team_id"]),
        )

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    resp = client.post(f"/chat/{conv_id}/send", data={"message": "another question"})
    assert resp.status_code == 429
    assert "budget" in resp.json()["reply"].lower()
    assert not called["value"]


def test_older_messages_have_code_stripped_from_resent_history(team_fixture, monkeypatch):
    """Regression test for the real Falcons usage that showed input tokens climbing from
    under 1,000 to over 7,000 across 8 turns refining one web app: only the single most
    recent message should keep its full fenced-block content when resent as context on
    the next turn — everything older gets the same stripped marker already used for the
    chat bubble display.
    """
    captured_main_messages = []

    class _CapturingClient:
        def __init__(self, main_text):
            self._main_text = main_text
            self.messages = SimpleNamespace(create=self._create)

        async def _create(self, **kwargs):
            system = kwargs.get("system", "")
            if "prompting-coach" in system:
                return _json_response(
                    {
                        "safety_category": "none",
                        "needs_coaching": False,
                        "coaching_tip": None,
                        "example_rewrite": None,
                    },
                    *PRECHECK_TOKENS,
                )
            if "safety classifier for an AI assistant's replies" in system:
                return _json_response({"safety_category": "none"}, *POSTCHECK_TOKENS)
            captured_main_messages.append(kwargs["messages"])
            return _text_response(self._main_text, *MAIN_TOKENS)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])
    conv_id = _default_conversation_id(client)

    def _send(message: str, reply_text: str):
        with _owner_conn() as conn:
            conn.execute(
                "UPDATE messages SET created_at = created_at - interval '10 seconds' "
                "WHERE team_id = %s AND role = 'user'",
                (team_fixture["team_id"],),
            )
        monkeypatch.setattr("app.claude_chat.get_client", lambda: _CapturingClient(reply_text))
        monkeypatch.setattr("app.moderation.get_client", lambda: _CapturingClient(reply_text))
        resp = client.post(f"/chat/{conv_id}/send", data={"message": message})
        assert resp.status_code == 200, resp.text

    _send("build me a counter app", "First draft:\n\n```html\n<html>v1</html>\n```\n\nTry it!")
    _send("make the button bigger", "Updated:\n\n```html\n<html>v2</html>\n```\n\nBigger now.")
    _send("change the color to blue", "Updated again:\n\n```html\n<html>v3</html>\n```\n\nBlue now.")

    # The third call's history includes both prior assistant replies (v1 and v2) as
    # context. v1 (two turns old) must be stripped; v2 (the immediately preceding
    # message) must still be fully present.
    third_call_history = captured_main_messages[-1]
    assistant_contents = [m["content"] for m in third_call_history if m["role"] == "assistant"]
    assert len(assistant_contents) == 2
    assert "<html>v1</html>" not in assistant_contents[0]
    assert "web app" in assistant_contents[0]  # the stripped marker, not the code itself
    assert "<html>v2</html>" in assistant_contents[1]


def test_attached_image_is_sent_as_a_vision_content_block(team_fixture, monkeypatch):
    """An image already uploaded to the project folder, attached via file_id, must reach
    the main model as a real image content block (not just mentioned in text) and be
    recorded on the stored message so the transcript shows what was attached.
    """
    import io

    from app.moderation import ImagePrecheckResult

    async def _fake_precheck_image(data, media_type):
        return ImagePrecheckResult("none", "none")

    async def _fake_upload_bytes(storage_key, data, content_type):
        pass

    async def _fake_download_bytes(storage_key):
        return b"\x89PNG fake bytes"

    monkeypatch.setattr("app.routers.files.precheck_image", _fake_precheck_image)
    monkeypatch.setattr("app.routers.files.upload_bytes", _fake_upload_bytes)
    monkeypatch.setattr("app.routers.chat.download_bytes", _fake_download_bytes)

    captured_main_messages = []

    class _CapturingClient:
        def __init__(self):
            self.messages = SimpleNamespace(create=self._create)

        async def _create(self, **kwargs):
            system = kwargs.get("system", "")
            if "prompting-coach" in system:
                return _json_response(
                    {
                        "safety_category": "none",
                        "needs_coaching": False,
                        "coaching_tip": None,
                        "example_rewrite": None,
                    },
                    *PRECHECK_TOKENS,
                )
            if "safety classifier for an AI assistant's replies" in system:
                return _json_response({"safety_category": "none"}, *POSTCHECK_TOKENS)
            captured_main_messages.append(kwargs["messages"])
            return _text_response("I can see your mockup — nice layout!", *MAIN_TOKENS)

    client = TestClient(app)
    _login(client, team_fixture["team_code"], team_fixture["pin"])

    upload_resp = client.post(
        "/files/upload",
        files={"file": ("mockup.png", io.BytesIO(b"fake png bytes"), "image/png")},
    )
    assert upload_resp.status_code == 200

    with _owner_conn() as conn:
        (file_id,) = conn.execute(
            "SELECT id FROM team_files WHERE team_id = %s", (team_fixture["team_id"],)
        ).fetchone()

    monkeypatch.setattr("app.claude_chat.get_client", lambda: _CapturingClient())
    monkeypatch.setattr("app.moderation.get_client", lambda: _CapturingClient())

    conv_id = _default_conversation_id(client)
    resp = client.post(
        f"/chat/{conv_id}/send",
        data={"message": "what do you think of this design?", "file_id": str(file_id)},
    )
    assert resp.status_code == 200, resp.text

    sent_content = captured_main_messages[-1][-1]["content"]
    assert isinstance(sent_content, list)
    image_block = next(b for b in sent_content if b["type"] == "image")
    assert image_block["source"]["media_type"] == "image/png"
    text_block = next(b for b in sent_content if b["type"] == "text")
    assert text_block["text"] == "what do you think of this design?"

    with _owner_conn() as conn:
        (attachment_file_id,) = conn.execute(
            "SELECT attachment_file_id FROM messages WHERE team_id = %s AND role = 'user'",
            (team_fixture["team_id"],),
        ).fetchone()
        assert str(attachment_file_id) == str(file_id)


def test_send_message_blocked_by_kill_switch(team_fixture, monkeypatch):
    monkeypatch.setenv("PAUSE_ALL", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        _login(client, team_fixture["team_code"], team_fixture["pin"])
        conv_id = _default_conversation_id(client)

        resp = client.post(f"/chat/{conv_id}/send", data={"message": "hello"})
        assert resp.status_code == 503
    finally:
        get_settings.cache_clear()
