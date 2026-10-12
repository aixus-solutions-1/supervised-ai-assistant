"""Extracts fenced-code-block content out of a Claude reply for display in a separate
panel, instead of buried inline in the chat bubble — covers all three of the program's
use cases (debugging code, pitch drafts, runnable web apps) with one mechanism: a fenced
block tagged "pitch" is a pitch draft, a block tagged "html"/"htm" is a runnable web app
(rendered live in a sandboxed iframe, see templates/chat.html), any other fenced block is
plain code. See app/system_prompt.py for the instruction establishing this convention
with the model — a "webapp" block must be one complete, self-contained HTML document
(inline <style>/<script>), not a fragment, since it's rendered as-is.

Extraction is computed on demand from the stored message text, never stored separately —
the database always holds the one full, original reply; a panel's contents are just a
view derived from it, so there's nothing to keep in sync.
"""

from __future__ import annotations

import re

_FENCE_RE = re.compile(r"```([a-zA-Z0-9_+-]*)[ \t]*\n(.*?)```", re.DOTALL)
_WEBAPP_LANGUAGES = {"html", "htm"}


def extract_artifacts(text: str) -> list[dict]:
    """Returns a list of {"kind": "code"|"pitch"|"webapp", "language": str, "content":
    str}, one per fenced block found in `text`, in the order they appear.
    """
    artifacts = []
    for match in _FENCE_RE.finditer(text):
        language = match.group(1).strip().lower()
        content = match.group(2).strip("\n")
        if not content.strip():
            continue
        if language == "pitch":
            kind = "pitch"
        elif language in _WEBAPP_LANGUAGES:
            kind = "webapp"
        else:
            kind = "code"
        artifacts.append({"kind": kind, "language": language or "text", "content": content})
    return artifacts


def strip_artifacts_for_display(text: str) -> str:
    """Replaces each fenced block with a short marker pointing at the panel, so the chat
    bubble doesn't repeat content that's already shown there in full.
    """

    def _replace(match: re.Match) -> str:
        language = match.group(1).strip().lower()
        if language == "pitch":
            label = "pitch draft"
        elif language in _WEBAPP_LANGUAGES:
            label = "web app"
        elif language:
            label = f"{language} code"
        else:
            label = "code"
        return f"[See the {label} in the panel →]"

    return _FENCE_RE.sub(_replace, text).strip()
