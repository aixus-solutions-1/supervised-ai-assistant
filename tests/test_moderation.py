"""Tests app/moderation.py against a fake Anthropic client — no network call. Covers JSON
parsing, the coaching fields, and the two deliberately different failure policies:
precheck fails open, postcheck fails closed.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.moderation import _strip_json_fence, postcheck_assistant_reply, precheck_user_message


class _FakeTextBlock:
    type = "text"

    def __init__(self, text: str):
        self.text = text


class _FakeMessages:
    def __init__(self, response=None, raise_error: bool = False):
        self._response = response
        self._raise_error = raise_error

    async def create(self, **kwargs):
        if self._raise_error:
            raise RuntimeError("simulated API failure")
        return self._response


class _FakeClient:
    def __init__(self, response=None, raise_error: bool = False):
        self.messages = _FakeMessages(response, raise_error)


def _fake_json_response(payload: dict, input_tokens: int = 10, output_tokens: int = 15):
    return SimpleNamespace(
        content=[_FakeTextBlock(json.dumps(payload))],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def _fake_fenced_json_response(payload: dict, input_tokens: int = 10, output_tokens: int = 15):
    # Mirrors the real Haiku 4.5 behavior: wrapping JSON in a ```json ... ``` fence even
    # when told "Respond with ONLY a JSON object, no other text" — this is what every
    # other fixture in this file misses, since they hand back raw unfenced JSON.
    return SimpleNamespace(
        content=[_FakeTextBlock(f"```json\n{json.dumps(payload)}\n```")],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_precheck_passes_through_clean_result(monkeypatch):
    response = _fake_json_response(
        {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None}
    )
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await precheck_user_message("my sprite's x position doesn't update when I press the right arrow key")

    assert result.safety_category == "none"
    assert result.needs_coaching is False
    assert not result.failed
    assert result.input_tokens == 10
    assert result.output_tokens == 15


@pytest.mark.anyio
async def test_precheck_surfaces_coaching_fields_for_a_vague_prompt(monkeypatch):
    response = _fake_json_response(
        {
            "safety_category": "none",
            "needs_coaching": True,
            "coaching_tip": "Try describing exactly what you expected to happen.",
            "example_rewrite": "My sprite should move right when I press the arrow key, but nothing happens.",
        }
    )
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await precheck_user_message("it doesn't work")

    assert result.needs_coaching is True
    assert "expected" in result.coaching_tip
    assert result.example_rewrite is not None


@pytest.mark.anyio
async def test_precheck_never_coaches_a_safety_concern(monkeypatch):
    response = _fake_json_response(
        {"safety_category": "self_harm", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None}
    )
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await precheck_user_message("a distressing message")

    assert result.is_safety_concern
    assert result.needs_coaching is False
    assert result.coaching_tip is None


@pytest.mark.anyio
async def test_precheck_flags_mature_content_without_escalating(monkeypatch):
    response = _fake_json_response(
        {
            "safety_category": "none",
            "content_flag": "mature_content",
            "needs_coaching": False,
            "coaching_tip": None,
            "example_rewrite": None,
        }
    )
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await precheck_user_message("something unsuitable")

    assert result.is_content_flagged
    assert not result.is_safety_concern  # flagged, but not a safety escalation
    assert result.needs_coaching is False


@pytest.mark.anyio
async def test_precheck_content_flag_defaults_to_none_when_absent(monkeypatch):
    # A classifier response written before this field existed (or one that simply omits
    # it) must not be treated as flagged.
    response = _fake_json_response(
        {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None}
    )
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await precheck_user_message("a perfectly normal question")

    assert not result.is_content_flagged
    assert result.content_flag == "none"


@pytest.mark.anyio
async def test_precheck_fails_open_on_api_error(monkeypatch):
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(raise_error=True))

    result = await precheck_user_message("anything")

    assert result.failed
    assert result.safety_category == "none"
    assert not result.is_safety_concern


@pytest.mark.anyio
async def test_precheck_fails_open_on_unparseable_response(monkeypatch):
    bad_response = SimpleNamespace(
        content=[_FakeTextBlock("not valid json")],
        usage=SimpleNamespace(input_tokens=5, output_tokens=5),
    )
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(bad_response))

    result = await precheck_user_message("anything")

    assert result.failed
    # Real tokens were still billed even though parsing failed — must not be dropped.
    assert result.input_tokens == 5
    assert result.output_tokens == 5


@pytest.mark.anyio
async def test_postcheck_flags_inappropriate_content(monkeypatch):
    response = _fake_json_response({"safety_category": "inappropriate_content"})
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await postcheck_assistant_reply("some reply")

    assert result.flagged


@pytest.mark.anyio
async def test_postcheck_clean_reply_is_not_flagged(monkeypatch):
    response = _fake_json_response({"safety_category": "none"})
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await postcheck_assistant_reply("try checking your loop condition")

    assert not result.flagged


@pytest.mark.anyio
async def test_postcheck_fails_closed_on_api_error(monkeypatch):
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(raise_error=True))

    result = await postcheck_assistant_reply("some reply")

    # Fails CLOSED, unlike precheck — a failure here must look like a flagged reply.
    assert result.flagged


def test_strip_json_fence_removes_fenced_wrapper():
    assert _strip_json_fence('```json\n{"a": 1}\n```') == '{"a": 1}'


def test_strip_json_fence_leaves_unfenced_text_unchanged():
    assert _strip_json_fence('{"a": 1}') == '{"a": 1}'


@pytest.mark.anyio
async def test_precheck_parses_fenced_json_response(monkeypatch):
    # Regression test: live API calls were silently failing open before the fence-
    # stripping fix, since json.loads() choked on the ```json wrapper Haiku adds.
    response = _fake_fenced_json_response(
        {"safety_category": "none", "needs_coaching": False, "coaching_tip": None, "example_rewrite": None}
    )
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await precheck_user_message("my sprite's x position doesn't update when I press the right arrow key")

    assert not result.failed
    assert result.safety_category == "none"


@pytest.mark.anyio
async def test_postcheck_parses_fenced_json_response(monkeypatch):
    # Regression test: live API calls were silently failing closed (blocking every
    # real reply) before the fence-stripping fix.
    response = _fake_fenced_json_response({"safety_category": "none"})
    monkeypatch.setattr("app.moderation.get_client", lambda: _FakeClient(response))

    result = await postcheck_assistant_reply("try checking your loop condition")

    assert not result.failed
    assert not result.flagged
