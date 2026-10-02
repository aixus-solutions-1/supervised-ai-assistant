"""Real-time safety-escalation notification: a log line, always, plus an email when SMTP
is configured.

Plain SMTP (stdlib smtplib + email), not a provider-specific API — this means either a
Gmail App Password or a dedicated transactional provider's SMTP credentials work with
this exact code; only the SMTP_HOST/SMTP_USERNAME/SMTP_PASSWORD values in .env change.

notify_escalation is async and offloads the blocking smtplib call via asyncio.to_thread
rather than pulling in an async SMTP library — this runs inside the same request handling
a student's message, and a network call to an SMTP server must not stall the event loop
for every other team's concurrent request while it sends.

Sending is best-effort and fails open: the safety_escalations row (the actual source of
truth, visible on /admin/escalations) is always written by the caller before this runs, so
an email delivery failure here is logged, never raised — a flaky SMTP connection must
never break sending a reply to a student.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage

from app.config import get_settings

logger = logging.getLogger("safety_escalation")


async def notify_escalation(team_id: str, category: str, message_id: str) -> None:
    logger.warning(
        "SAFETY ESCALATION — team=%s category=%s message=%s", team_id, category, message_id
    )
    await asyncio.to_thread(_send_escalation_email, team_id, category, message_id)


def _send_escalation_email(team_id: str, category: str, message_id: str) -> None:
    settings = get_settings()
    recipients = settings.escalation_notify_emails_list

    if not settings.smtp_host or not recipients:
        logger.warning(
            "Escalation email not sent — SMTP is not configured (SMTP_HOST / "
            "ESCALATION_NOTIFY_EMAILS). The safety_escalations row still exists and is "
            "visible on /admin/escalations, but right now this log line is the only "
            "alert. Configure SMTP before any real student uses this system."
        )
        return

    message = EmailMessage()
    message["Subject"] = f"[AIXUS Youth Assistant] Safety escalation — {category}"
    message["From"] = settings.smtp_from or settings.smtp_username
    message["To"] = ", ".join(recipients)
    message.set_content(
        f"A message from team {team_id} was flagged: {category}.\n\n"
        f"Review it on the admin escalations page (message id {message_id}).\n\n"
        "This is an automated notification — do not reply to this email."
    )

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
            server.starttls()
            server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(message)
    except Exception:
        logger.exception(
            "Failed to send escalation email for team=%s category=%s — the "
            "safety_escalations row still exists regardless of this failure.",
            team_id,
            category,
        )
