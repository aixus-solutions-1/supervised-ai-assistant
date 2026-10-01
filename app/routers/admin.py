"""Admin (instructor/coordinator) login and the team/cohort provisioning surface. One
shared login for both people — see docs/session-notes/2026-09-30.md's "same access for
both" decision. TOTP is required on every login, not just enrollment, since this account
can read children's conversations.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import hash_secret, verify_secret, verify_totp_code
from app.db import admin_connection
from app.dependencies import CurrentAdmin, require_admin
from app.killswitch import assert_action_allowed
from app.rate_limit import is_locked_out, record_attempt
from app.sessions import ADMIN_COOKIE_MAX_AGE, ADMIN_COOKIE_NAME, create_admin_cookie
from app.team_codes import generate_pin, generate_team_code
from app.templates import templates

router = APIRouter(prefix="/admin")

GENERIC_LOGIN_ERROR = "Username, password, or code isn't right."
LOCKOUT_ERROR = "Too many attempts. Wait 15 minutes and try again."

# Same timing-attack defense as team_auth.py — always verify against something.
_DUMMY_PASSWORD_HASH = hash_secret("no-such-admin-account-exists")


@router.get("/login", response_class=HTMLResponse)
async def admin_login_form(request: Request):
    return templates.TemplateResponse(request, "admin_login.html", {"error": None})


@router.post("/login", response_class=HTMLResponse)
async def admin_login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    totp_code: str = Form(...),
):
    username = username.strip()

    async with admin_connection() as conn:
        if await is_locked_out(conn, "admin", username):
            return templates.TemplateResponse(
                request, "admin_login.html", {"error": LOCKOUT_ERROR}, status_code=429
            )

        row = await (
            await conn.execute(
                "SELECT id, password_hash, totp_secret FROM admins WHERE username = %s",
                (username,),
            )
        ).fetchone()

        password_hash = row[1] if row is not None else _DUMMY_PASSWORD_HASH
        password_ok = verify_secret(password, password_hash)
        totp_ok = row is not None and verify_totp_code(row[2], totp_code)
        valid = row is not None and password_ok and totp_ok

        await record_attempt(conn, "admin", username, succeeded=valid)

        if not valid:
            return templates.TemplateResponse(
                request, "admin_login.html", {"error": GENERIC_LOGIN_ERROR}, status_code=401
            )

        admin_id = row[0]

    response = RedirectResponse(url="/admin", status_code=303)
    response.set_cookie(
        ADMIN_COOKIE_NAME,
        create_admin_cookie(str(admin_id)),
        max_age=ADMIN_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
    )
    return response


@router.post("/logout")
async def admin_logout():
    response = RedirectResponse(url="/admin/login", status_code=303)
    response.delete_cookie(ADMIN_COOKIE_NAME)
    return response


@router.get("", response_class=HTMLResponse)
async def admin_dashboard(request: Request, admin: CurrentAdmin = Depends(require_admin)):
    async with admin_connection() as conn:
        cohorts = await (
            await conn.execute(
                "SELECT id, label, starts_on, ends_on FROM cohorts ORDER BY starts_on DESC"
            )
        ).fetchall()

        teams_by_cohort: dict[str, list] = {}
        for cohort_id, *_ in cohorts:
            teams = await (
                await conn.execute(
                    "SELECT id, team_code, active, consent_confirmed, spent_micros, "
                    "budget_cap_micros FROM teams WHERE cohort_id = %s ORDER BY team_code",
                    (cohort_id,),
                )
            ).fetchall()
            teams_by_cohort[str(cohort_id)] = teams

    return templates.TemplateResponse(
        request,
        "admin_dashboard.html",
        {"admin": admin, "cohorts": cohorts, "teams_by_cohort": teams_by_cohort},
    )


@router.post("/cohorts")
async def create_cohort(
    label: str = Form(...),
    starts_on: str = Form(...),
    ends_on: str = Form(...),
    admin: CurrentAdmin = Depends(require_admin),
):
    assert_action_allowed("create_cohort")
    async with admin_connection() as conn:
        await conn.execute(
            "INSERT INTO cohorts (label, starts_on, ends_on) VALUES (%s, %s, %s)",
            (label.strip(), starts_on, ends_on),
        )
    return RedirectResponse(url="/admin", status_code=303)


@router.post("/teams", response_class=HTMLResponse)
async def create_team(
    request: Request, cohort_id: str = Form(...), admin: CurrentAdmin = Depends(require_admin)
):
    assert_action_allowed("create_team")
    pin = generate_pin()
    pin_hash = hash_secret(pin)

    async with admin_connection() as conn:
        team_code = await generate_team_code(conn)
        await conn.execute(
            "INSERT INTO teams (cohort_id, team_code, pin_hash) VALUES (%s, %s, %s)",
            (cohort_id, team_code, pin_hash),
        )

    return templates.TemplateResponse(
        request, "team_created.html", {"admin": admin, "team_code": team_code, "pin": pin}
    )


@router.post("/teams/{team_id}/reset-pin", response_class=HTMLResponse)
async def reset_team_pin(request: Request, team_id: str, admin: CurrentAdmin = Depends(require_admin)):
    assert_action_allowed("reset_team_pin")
    pin = generate_pin()
    pin_hash = hash_secret(pin)

    async with admin_connection() as conn:
        row = await (
            await conn.execute(
                "UPDATE teams SET pin_hash = %s WHERE id = %s RETURNING team_code",
                (pin_hash, team_id),
            )
        ).fetchone()

    if row is None:
        return RedirectResponse(url="/admin", status_code=303)

    return templates.TemplateResponse(
        request, "team_created.html", {"admin": admin, "team_code": row[0], "pin": pin}
    )


@router.post("/teams/{team_id}/confirm-consent")
async def confirm_consent(team_id: str, admin: CurrentAdmin = Depends(require_admin)):
    assert_action_allowed("confirm_consent")
    async with admin_connection() as conn:
        await conn.execute("UPDATE teams SET consent_confirmed = true WHERE id = %s", (team_id,))
    return RedirectResponse(url="/admin", status_code=303)
