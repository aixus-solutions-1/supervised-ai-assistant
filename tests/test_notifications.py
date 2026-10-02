"""Tests for app/notifications.py's email sending — mocks smtplib entirely, no real
network call, no real credentials needed.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.config import get_settings
from app.notifications import notify_escalation


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _set_smtp_env(monkeypatch, **overrides):
    defaults = {
        "SMTP_HOST": "smtp.example.com",
        "SMTP_PORT": "587",
        "SMTP_USERNAME": "bot@example.com",
        "SMTP_PASSWORD": "app-password",
        "SMTP_FROM": "bot@example.com",
        "ESCALATION_NOTIFY_EMAILS": "instructor@example.com,coordinator@example.com",
    }
    defaults.update(overrides)
    for key, value in defaults.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


@pytest.mark.anyio
async def test_notify_escalation_sends_email_when_smtp_configured(monkeypatch):
    _set_smtp_env(monkeypatch)
    try:
        with patch("app.notifications.smtplib.SMTP") as mock_smtp_cls:
            mock_server = MagicMock()
            mock_smtp_cls.return_value.__enter__.return_value = mock_server

            await notify_escalation("team-123", "self_harm", "msg-456")

            mock_smtp_cls.assert_called_once_with("smtp.example.com", 587, timeout=10)
            mock_server.starttls.assert_called_once()
            mock_server.login.assert_called_once_with("bot@example.com", "app-password")
            mock_server.send_message.assert_called_once()

            sent_message = mock_server.send_message.call_args[0][0]
            assert sent_message["To"] == "instructor@example.com, coordinator@example.com"
            assert "self_harm" in sent_message["Subject"]
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_notify_escalation_does_not_raise_when_smtp_unconfigured(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "")
    monkeypatch.setenv("ESCALATION_NOTIFY_EMAILS", "")
    get_settings.cache_clear()
    try:
        with patch("app.notifications.smtplib.SMTP") as mock_smtp_cls:
            await notify_escalation("team-123", "self_harm", "msg-456")
            mock_smtp_cls.assert_not_called()
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_notify_escalation_does_not_raise_when_smtp_connection_fails(monkeypatch):
    _set_smtp_env(monkeypatch)
    try:
        with patch("app.notifications.smtplib.SMTP", side_effect=OSError("connection refused")):
            # Must not raise — a flaky SMTP server must never break the chat request that
            # triggered this escalation.
            await notify_escalation("team-123", "self_harm", "msg-456")
    finally:
        get_settings.cache_clear()
