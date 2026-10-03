"""Team code and PIN generation. Codes are WORD + 2 digits (e.g. "FALCON07") rather than a
manually curated list of N names — per the growth decision (session-notes 2026-09-30), the
program isn't capped at 4 teams, so the namespace needs headroom beyond a handful of
hand-picked animal names.
"""

from __future__ import annotations

import re
import secrets

from psycopg import AsyncConnection

_WORDS = [
    "FALCON", "OTTER", "MANGO", "CORAL", "EMBER", "ORBIT", "PIXEL", "COMET",
    "MAPLE", "TIGER", "RIVER", "STORM", "GLADE", "AMBER", "QUARTZ", "SPARK",
    "HARBOR", "MEADOW", "GRANITE", "LAGOON", "SIERRA", "THISTLE", "ZEPHYR", "CANYON",
]

# A custom team code is still something an 11-13 year old has to type correctly on the
# login screen, so it's held to the same shape as an auto-generated one: no spaces, no
# symbols that are easy to mistype or ambiguous out loud.
_CUSTOM_CODE_RE = re.compile(r"^[A-Z0-9_-]{1,32}$")


def normalize_custom_code(raw: str) -> str:
    """Matches team_auth.py's login-side normalization (strip + uppercase) so a name
    typed here is exactly what a student will need to type back later.
    """
    return raw.strip().upper()


def is_valid_team_code(code: str) -> bool:
    return bool(_CUSTOM_CODE_RE.fullmatch(code))


async def generate_team_code(conn: AsyncConnection) -> str:
    for _ in range(50):
        candidate = f"{secrets.choice(_WORDS)}{secrets.randbelow(100):02d}"
        exists = await (
            await conn.execute("SELECT 1 FROM teams WHERE team_code = %s", (candidate,))
        ).fetchone()
        if not exists:
            return candidate
    raise RuntimeError("Could not generate a unique team code after 50 attempts.")


def generate_pin() -> str:
    return f"{secrets.randbelow(10000):04d}"
