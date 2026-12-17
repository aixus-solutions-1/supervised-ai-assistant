"""Admin (instructor/coordinator) login and the team/cohort provisioning surface. One
shared login for both people — see docs/session-notes/2026-09-30.md's "same access for
both" decision. TOTP is required on every login, not just enrollment, since this account
can read children's conversations.
"""

from __future__ import annotations

import psycopg
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import hash_secret, verify_secret, verify_totp_code
from app.conversations import get_or_create_daily_budget
from app.db import admin_connection
from app.dependencies import CurrentAdmin, require_admin
from app.killswitch import assert_action_allowed
from app.rate_limit import is_locked_out, record_attempt
from app.retention import delete_team_data, sweep_expired_conversations
from app.sessions import ADMIN_COOKIE_MAX_AGE, ADMIN_COOKIE_NAME, create_admin_cookie
from app.team_codes import generate_pin, generate_team_code, is_valid_team_code, normalize_custom_code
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
async def admin_dashboard(
    request: Request,
    admin: CurrentAdmin = Depends(require_admin),
    swept: int | None = None,
    skipped: int | None = None,
    deleted_conversations: int | None = None,
    delete_error: int | None = None,
    team_name_error: str | None = None,
):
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

        (unacknowledged_count,) = await (
            await conn.execute(
                "SELECT count(*) FROM safety_escalations WHERE acknowledged_at IS NULL"
            )
        ).fetchone()

    return templates.TemplateResponse(
        request,
        "admin_dashboard.html",
        {
            "admin": admin,
            "cohorts": cohorts,
            "teams_by_cohort": teams_by_cohort,
            "unacknowledged_count": unacknowledged_count,
            "swept": swept,
            "skipped": skipped,
            "deleted_conversations": deleted_conversations,
            "delete_error": delete_error,
            "team_name_error": team_name_error,
        },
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
    request: Request,
    cohort_id: str = Form(...),
    team_name: str = Form(""),
    admin: CurrentAdmin = Depends(require_admin),
):
    assert_action_allowed("create_team")

    # A blank name keeps the old auto-generated behavior; a name that's provided has to
    # pass the same shape rules as an auto-generated code, since a student still has to
    # type it back on the login screen.
    custom_code = normalize_custom_code(team_name)
    if custom_code and not is_valid_team_code(custom_code):
        return RedirectResponse(url="/admin?team_name_error=invalid", status_code=303)

    pin = generate_pin()
    pin_hash = hash_secret(pin)

    async with admin_connection() as conn:
        if custom_code:
            existing = await (
                await conn.execute("SELECT 1 FROM teams WHERE team_code = %s", (custom_code,))
            ).fetchone()
            if existing is not None:
                return RedirectResponse(url="/admin?team_name_error=taken", status_code=303)
            team_code = custom_code
        else:
            team_code = await generate_team_code(conn)

        try:
            await conn.execute(
                "INSERT INTO teams (cohort_id, team_code, pin_hash) VALUES (%s, %s, %s)",
                (cohort_id, team_code, pin_hash),
            )
        except psycopg.errors.UniqueViolation:
            # Belt-and-suspenders against the rare race between the check above and this
            # insert — two near-simultaneous creations of the same name, not a concern the
            # proactive check alone fully closes.
            return RedirectResponse(url="/admin?team_name_error=taken", status_code=303)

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


@router.post("/teams/{team_id}/add-budget")
async def add_budget(
    team_id: str,
    tokens: int = Form(...),
    reason: str = Form(""),
    admin: CurrentAdmin = Depends(require_admin),
):
    assert_action_allowed("add_budget")
    if tokens <= 0:
        return RedirectResponse(url="/admin", status_code=303)

    async with admin_connection() as conn:
        team_row = await (
            await conn.execute("SELECT cohort_id FROM teams WHERE id = %s", (team_id,))
        ).fetchone()
        if team_row is None:
            return RedirectResponse(url="/admin", status_code=303)
        cohort_id = team_row[0]

        # Targets *today's* shared budget pool, not the team's future-day default — an
        # instructor granting a top-up mid-session shouldn't silently change every day
        # after it. Shared across every chat thread the team has open today (M11).
        budget_id, _, _ = await get_or_create_daily_budget(conn, cohort_id, team_id)

        await conn.execute(
            "UPDATE team_daily_budgets SET session_token_budget = session_token_budget + %s WHERE id = %s",
            (tokens, budget_id),
        )
        await conn.execute(
            "INSERT INTO budget_overrides (cohort_id, team_id, team_daily_budget_id, admin_id, "
            "tokens_added, reason) VALUES (%s, %s, %s, %s, %s, %s)",
            (cohort_id, team_id, budget_id, admin.admin_id, tokens, reason.strip() or None),
        )

    return RedirectResponse(url="/admin", status_code=303)


REVIEW_PAGE_SIZE = 20


@router.get("/review", response_class=HTMLResponse)
async def review_list(request: Request, page: int = 1, admin: CurrentAdmin = Depends(require_admin)):
    page = max(page, 1)
    offset = (page - 1) * REVIEW_PAGE_SIZE

    async with admin_connection() as conn:
        (total,) = await (await conn.execute("SELECT count(*) FROM conversations")).fetchone()

        conversations = await (
            await conn.execute(
                """
                SELECT c.id, co.label, t.team_code, c.title, c.started_at, c.tokens_used,
                       (SELECT count(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count,
                       (SELECT count(*) FROM messages m WHERE m.conversation_id = c.id
                            AND m.moderation_flag) AS flagged_count
                FROM conversations c
                JOIN cohorts co ON co.id = c.cohort_id
                JOIN teams t ON t.id = c.team_id
                ORDER BY c.started_at DESC
                LIMIT %s OFFSET %s
                """,
                (REVIEW_PAGE_SIZE, offset),
            )
        ).fetchall()

    total_pages = max((total + REVIEW_PAGE_SIZE - 1) // REVIEW_PAGE_SIZE, 1)

    return templates.TemplateResponse(
        request,
        "admin_review.html",
        {
            "admin": admin,
            "conversations": conversations,
            "page": page,
            "total_pages": total_pages,
        },
    )


@router.get("/review/{conversation_id}", response_class=HTMLResponse)
async def review_transcript(
    request: Request, conversation_id: str, admin: CurrentAdmin = Depends(require_admin)
):
    async with admin_connection() as conn:
        header = await (
            await conn.execute(
                """
                SELECT co.label, t.team_code, c.title, c.session_label, c.started_at
                FROM conversations c
                JOIN cohorts co ON co.id = c.cohort_id
                JOIN teams t ON t.id = c.team_id
                WHERE c.id = %s
                """,
                (conversation_id,),
            )
        ).fetchone()

        if header is None:
            return RedirectResponse(url="/admin/review", status_code=303)

        messages = await (
            await conn.execute(
                "SELECT role, content, coaching_tip, coaching_example_rewrite, "
                "moderation_flag, moderation_category, created_at FROM messages "
                "WHERE conversation_id = %s ORDER BY created_at",
                (conversation_id,),
            )
        ).fetchall()

        # Every transcript view is logged — this access is a privileged cross-team read,
        # not a routine one, per the access-logging pattern in the internal cockpit review.
        await conn.execute(
            "INSERT INTO instructor_access_log (admin_id, conversation_id) VALUES (%s, %s)",
            (admin.admin_id, conversation_id),
        )

    cohort_label, team_code, title, session_label, started_at = header

    return templates.TemplateResponse(
        request,
        "admin_transcript.html",
        {
            "admin": admin,
            "cohort_label": cohort_label,
            "team_code": team_code,
            "title": title,
            "session_label": session_label,
            "started_at": started_at,
            "messages": messages,
        },
    )


@router.get("/escalations", response_class=HTMLResponse)
async def escalations_inbox(request: Request, admin: CurrentAdmin = Depends(require_admin)):
    async with admin_connection() as conn:
        escalations = await (
            await conn.execute(
                """
                SELECT se.id, se.category, se.created_at, se.acknowledged_by, se.acknowledged_at,
                       t.team_code, co.label, m.content, m.conversation_id
                FROM safety_escalations se
                JOIN teams t ON t.id = se.team_id
                JOIN cohorts co ON co.id = se.cohort_id
                JOIN messages m ON m.id = se.message_id
                ORDER BY (se.acknowledged_at IS NULL) DESC, se.created_at DESC
                """
            )
        ).fetchall()

    return templates.TemplateResponse(
        request, "admin_escalations.html", {"admin": admin, "escalations": escalations}
    )


@router.post("/escalations/{escalation_id}/acknowledge")
async def acknowledge_escalation(escalation_id: str, admin: CurrentAdmin = Depends(require_admin)):
    assert_action_allowed("acknowledge_escalation")
    async with admin_connection() as conn:
        await conn.execute(
            "UPDATE safety_escalations SET acknowledged_by = %s, acknowledged_at = now() "
            "WHERE id = %s",
            (admin.admin_id, escalation_id),
        )
    return RedirectResponse(url="/admin/escalations", status_code=303)


@router.post("/retention/sweep")
async def run_retention_sweep(admin: CurrentAdmin = Depends(require_admin)):
    assert_action_allowed("retention_sweep")
    async with admin_connection() as conn:
        summary = await sweep_expired_conversations(conn)
    return RedirectResponse(
        url=f"/admin?swept={summary['deleted']}&skipped={summary['skipped']}", status_code=303
    )


@router.post("/teams/{team_id}/delete-data")
async def delete_team_data_route(
    team_id: str,
    confirm_team_code: str = Form(...),
    admin: CurrentAdmin = Depends(require_admin),
):
    assert_action_allowed("delete_team_data")
    async with admin_connection() as conn:
        team_row = await (
            await conn.execute("SELECT team_code FROM teams WHERE id = %s", (team_id,))
        ).fetchone()

        if team_row is None or team_row[0] != confirm_team_code.strip().upper():
            return RedirectResponse(url="/admin?delete_error=1", status_code=303)

        deleted_count = await delete_team_data(conn, team_id)

    return RedirectResponse(url=f"/admin?deleted_conversations={deleted_count}", status_code=303)
