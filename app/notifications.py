"""Real-time safety-escalation notification. PLACEHOLDER: no email/SMS provider is
configured yet (needs SMTP or a transactional email service credential, per
PHASE1_TASKS.md M7), so this currently only logs. The escalation row itself is always
written to `safety_escalations` regardless of whether this function can notify anyone —
the instructor review surface (M8) can see it even if this log line is the only alert
that fires. Wire in a real provider before any real student uses this system; a crisis
disclosure that only reaches a server log nobody is watching is not an acceptable
substitute for an actual page/email.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("safety_escalation")


def notify_escalation(team_id: str, category: str, message_id: str) -> None:
    logger.warning(
        "SAFETY ESCALATION — team=%s category=%s message=%s (no notification channel "
        "configured yet; this log line is the only alert)",
        team_id,
        category,
        message_id,
    )
