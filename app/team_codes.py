"""Team code and PIN generation. Codes are WORD + 2 digits (e.g. "FALCON07") rather than a
manually curated list of N names — per the growth decision (session-notes 2026-09-30), the
program isn't capped at 4 teams, so the namespace needs headroom beyond a handful of
hand-picked animal names.
"""

from __future__ import annotations

import secrets

from psycopg import AsyncConnection

_WORDS = [
    "FALCON", "OTTER", "MANGO", "CORAL", "EMBER", "ORBIT", "PIXEL", "COMET",
    "MAPLE", "TIGER", "RIVER", "STORM", "GLADE", "AMBER", "QUARTZ", "SPARK",
    "HARBOR", "MEADOW", "GRANITE", "LAGOON", "SIERRA", "THISTLE", "ZEPHYR", "CANYON",
]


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
