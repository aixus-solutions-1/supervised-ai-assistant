"""FastAPI dependencies for the two auth domains. Each one validates the signed cookie,
then re-checks the underlying row is still active — a signature can be valid while a team
has since been deactivated or an admin's password/TOTP reset mid-session, and that must
take effect immediately, not at next cookie expiry.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Cookie, HTTPException, status

from app.db import admin_connection, unscoped_user_connection
from app.sessions import read_admin_cookie, read_team_cookie


@dataclass
class CurrentTeam:
    cohort_id: str
    team_id: str
    team_code: str


@dataclass
class CurrentAdmin:
    admin_id: str
    username: str


def _redirect(location: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": location})


async def require_team(team_session: str | None = Cookie(default=None)) -> CurrentTeam:
    payload = read_team_cookie(team_session) if team_session else None
    if payload is None:
        raise _redirect("/login")

    async with unscoped_user_connection() as conn:
        row = await (
            await conn.execute(
                "SELECT team_code, active, consent_confirmed FROM teams "
                "WHERE id = %s AND cohort_id = %s",
                (payload["team_id"], payload["cohort_id"]),
            )
        ).fetchone()

    if row is None or not row[1] or not row[2]:
        raise _redirect("/login")

    return CurrentTeam(cohort_id=payload["cohort_id"], team_id=payload["team_id"], team_code=row[0])


async def require_admin(admin_session: str | None = Cookie(default=None)) -> CurrentAdmin:
    payload = read_admin_cookie(admin_session) if admin_session else None
    if payload is None:
        raise _redirect("/admin/login")

    async with admin_connection() as conn:
        row = await (
            await conn.execute("SELECT username FROM admins WHERE id = %s", (payload["admin_id"],))
        ).fetchone()

    if row is None:
        raise _redirect("/admin/login")

    return CurrentAdmin(admin_id=payload["admin_id"], username=row[0])
