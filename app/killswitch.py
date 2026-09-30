"""Kill switch — reimplements the cockpit's api/_lib/killSwitch.ts pattern in Python.

Pure env-var read, no side effects of its own. Call this after auth, before any
side-effecting action (a message send, a team creation, a PIN reset, a budget override) —
see PHASE1_TASKS.md M2 for the full call-site list. This must fail closed: if it can't
determine the action is allowed, it raises rather than lets the caller proceed.
"""

from app.config import get_settings


class KillSwitchError(RuntimeError):
    """Raised when an action is blocked by PAUSE_ALL or a named disabled action."""


def assert_action_allowed(action: str | None = None) -> None:
    settings = get_settings()

    if settings.pause_all:
        raise KillSwitchError("All actions are paused (PAUSE_ALL is set).")

    if action and action in settings.disabled_actions_set:
        raise KillSwitchError(f"Action '{action}' is disabled (DISABLED_ACTIONS).")
