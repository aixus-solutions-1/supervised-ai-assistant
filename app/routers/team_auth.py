"""Team code + PIN login — the student-facing auth domain. One generic failure message
regardless of which part was wrong (bad code vs. bad PIN vs. inactive vs. consent not yet
confirmed), matching the cockpit's magic-link hygiene (COCKPIT-REVIEW.md §2).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import hash_secret, verify_secret
from app.db import unscoped_user_connection
from app.dependencies import CurrentTeam, require_team
from app.rate_limit import is_locked_out, record_attempt
from app.sessions import TEAM_COOKIE_MAX_AGE, TEAM_COOKIE_NAME, create_team_cookie
from app.templates import templates

router = APIRouter()

GENERIC_LOGIN_ERROR = "That team code or PIN isn't right. Ask your instructor if you're stuck."
LOCKOUT_ERROR = "Too many attempts. Ask your instructor for help."

# Computed once at import time and compared against on every failed lookup, so a
# nonexistent team_code takes the same time to reject as a wrong PIN on a real one —
# without this, response timing would leak which team codes actually exist.
_DUMMY_HASH = hash_secret("no-such-team-code-exists")


@router.get("/login", response_class=HTMLResponse)
async def team_login_form(request: Request):
    return templates.TemplateResponse(request, "team_login.html", {"error": None})


@router.post("/login", response_class=HTMLResponse)
async def team_login_submit(request: Request, team_code: str = Form(...), pin: str = Form(...)):
    team_code = team_code.strip().upper()

    async with unscoped_user_connection() as conn:
        if await is_locked_out(conn, "team", team_code):
            return templates.TemplateResponse(
                request, "team_login.html", {"error": LOCKOUT_ERROR}, status_code=429
            )

        row = await (
            await conn.execute(
                "SELECT id, cohort_id, pin_hash, active, consent_confirmed "
                "FROM teams WHERE team_code = %s",
                (team_code,),
            )
        ).fetchone()

        pin_hash = row[2] if row is not None else _DUMMY_HASH
        pin_ok = verify_secret(pin, pin_hash)
        valid = row is not None and row[3] and row[4] and pin_ok

        await record_attempt(conn, "team", team_code, succeeded=valid)

        if not valid:
            return templates.TemplateResponse(
                request, "team_login.html", {"error": GENERIC_LOGIN_ERROR}, status_code=401
            )

        team_id, cohort_id = row[0], row[1]

    response = RedirectResponse(url="/chat", status_code=303)
    response.set_cookie(
        TEAM_COOKIE_NAME,
        create_team_cookie(str(cohort_id), str(team_id)),
        max_age=TEAM_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
    )
    return response


@router.post("/logout")
async def team_logout():
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(TEAM_COOKIE_NAME)
    return response


@router.get("/chat", response_class=HTMLResponse)
async def chat_placeholder(request: Request, team: CurrentTeam = Depends(require_team)):
    # Real chat lands in M5 — this confirms the login -> session -> protected-route path
    # works end to end before the Claude integration is built on top of it.
    return templates.TemplateResponse(request, "chat.html", {"team_code": team.team_code})
