"""Login lockout, backed by the login_attempts table rather than in-memory state — a
Railway redeploy must not reset an attacker's lockout window. Applies to both the team
code+PIN login and the admin username+password+TOTP login; scope keeps the two
identifier namespaces apart even though they share one table.
"""

from __future__ import annotations

from datetime import timedelta

from psycopg import AsyncConnection

MAX_ATTEMPTS = 5
LOCKOUT_WINDOW = timedelta(minutes=15)


async def is_locked_out(conn: AsyncConnection, scope: str, identifier: str) -> bool:
    row = await (
        await conn.execute(
            """
            SELECT count(*) FROM login_attempts
            WHERE scope = %s AND identifier = %s AND succeeded = false
              AND attempted_at > now() - %s::interval
            """,
            (scope, identifier, LOCKOUT_WINDOW),
        )
    ).fetchone()
    return row[0] >= MAX_ATTEMPTS


async def record_attempt(conn: AsyncConnection, scope: str, identifier: str, succeeded: bool) -> None:
    await conn.execute(
        "INSERT INTO login_attempts (scope, identifier, succeeded) VALUES (%s, %s, %s)",
        (scope, identifier, succeeded),
    )
    if succeeded:
        # A successful login clears the identifier's recent failures so a legitimate user
        # who mistyped a few times isn't left one attempt away from lockout next time.
        await conn.execute(
            """
            DELETE FROM login_attempts
            WHERE scope = %s AND identifier = %s AND succeeded = false
            """,
            (scope, identifier),
        )
