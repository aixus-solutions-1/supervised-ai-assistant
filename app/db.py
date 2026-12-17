"""Connection pools and tenant-context helpers — Python port of the cockpit's
api/_lib/db.ts pattern (see the internal cockpit review), split across two restricted runtime
roles instead of one:

- app_user: the team-facing chat surface. Every query runs inside tenant_connection(),
  which sets cohort_id/team_id session-locally via set_config so the RLS policies in
  migrations/0002_conversations.sql and 0003_audit.sql can enforce isolation at the
  database layer — a call site that forgets to filter still can't read across teams,
  because the filter lives in the policy, not the query.
- app_admin: the instructor/coordinator surface. Cross-team reads are a real RLS policy
  (`TO app_admin USING (true)`), not a bypass — gated above by the app's own
  TOTP-authenticated admin login, and callers are responsible for writing an
  instructor_access_log row alongside every transcript read (see PHASE1_TASKS.md M8).

Neither pool ever connects as the owner role (DATABASE_URL) — that's used only by
scripts/migrate.py, never at request time.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from app.config import get_settings

_user_pool: AsyncConnectionPool | None = None
_admin_pool: AsyncConnectionPool | None = None


async def get_user_pool() -> AsyncConnectionPool:
    global _user_pool
    if _user_pool is None:
        settings = get_settings()
        _user_pool = AsyncConnectionPool(settings.database_url_app, min_size=1, max_size=5, open=False)
        await _user_pool.open()
    return _user_pool


async def get_admin_pool() -> AsyncConnectionPool:
    global _admin_pool
    if _admin_pool is None:
        settings = get_settings()
        _admin_pool = AsyncConnectionPool(settings.database_url_admin, min_size=1, max_size=3, open=False)
        await _admin_pool.open()
    return _admin_pool


async def close_pools() -> None:
    global _user_pool, _admin_pool
    if _user_pool is not None:
        await _user_pool.close()
        _user_pool = None
    if _admin_pool is not None:
        await _admin_pool.close()
        _admin_pool = None


@asynccontextmanager
async def tenant_connection(cohort_id: str, team_id: str) -> AsyncIterator[AsyncConnection]:
    """A connection scoped to exactly one team, for the whole block. Wrapped in a
    transaction so the session-local set_config can't leak into a later, differently
    scoped request on the same pooled connection.
    """
    pool = await get_user_pool()
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.current_cohort', %s, true)", (str(cohort_id),))
            await conn.execute("SELECT set_config('app.current_team', %s, true)", (str(team_id),))
            yield conn


@asynccontextmanager
async def unscoped_user_connection() -> AsyncIterator[AsyncConnection]:
    """An app_user connection with no tenant context set — for the login lookup only,
    which has to search across all teams by team_code before it knows which team it is.
    RLS on `teams` is intentionally not enabled (see migrations/0001_init.sql) for exactly
    this reason; every other table app_user can reach stays scoped via tenant_connection().
    """
    pool = await get_user_pool()
    async with pool.connection() as conn:
        yield conn


@asynccontextmanager
async def admin_connection() -> AsyncIterator[AsyncConnection]:
    """An app_admin connection — cross-team reads, gated by the app's own admin auth."""
    pool = await get_admin_pool()
    async with pool.connection() as conn:
        yield conn
