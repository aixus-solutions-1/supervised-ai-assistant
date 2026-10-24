"""The project folder: a per-team store of uploaded images and reference documents. File
bytes live in Railway object storage (app/storage.py); this router handles the
app-layer access control (every download is ownership-checked against team_files before
the bucket is ever touched) and the upload-time safety gate for images
(app/moderation.py's precheck_image, fails closed — see that module's docstring).

Scope for this version: images (png/jpeg/gif/webp) can be attached to a chat message for
Claude to see (app/routers/chat.py); plain-text documents (.txt/.md) are stored for
browse/download only, not automatically injected into a chat's context.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.db import tenant_connection
from app.dependencies import CurrentTeam, require_team
from app.killswitch import assert_action_allowed
from app.moderation import precheck_image
from app.notifications import notify_escalation
from app.storage import download_bytes, new_storage_key, upload_bytes
from app.templates import templates

router = APIRouter(prefix="/files")

MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB — generous for a screenshot/mockup or a
# short instructions file, small enough that one upload can't meaningfully dent a team's
# storage or the request time budget.

_IMAGE_CONTENT_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_DOCUMENT_CONTENT_TYPES = {"text/plain", "text/markdown"}

TOO_LARGE_MESSAGE = "That file is too big — the limit is 10 MB."
UNSUPPORTED_TYPE_MESSAGE = (
    "That file type isn't supported yet — try an image (PNG/JPEG/GIF/WEBP) or a plain text file."
)
IMAGE_REJECTED_MESSAGE = (
    "That image couldn't be uploaded — ask your instructor if you think this is a mistake."
)


def _kind_for_content_type(content_type: str) -> str | None:
    if content_type in _IMAGE_CONTENT_TYPES:
        return "image"
    if content_type in _DOCUMENT_CONTENT_TYPES:
        return "document"
    return None


@router.get("", response_class=HTMLResponse)
async def list_files(
    request: Request, upload_error: str | None = None, team: CurrentTeam = Depends(require_team)
):
    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        files = await (
            await conn.execute(
                "SELECT id, filename, content_type, size_bytes, kind, created_at "
                "FROM team_files WHERE cohort_id = %s AND team_id = %s ORDER BY created_at DESC",
                (team.cohort_id, team.team_id),
            )
        ).fetchall()

    return templates.TemplateResponse(
        request,
        "files.html",
        {
            "team_code": team.team_code,
            "files": files,
            "upload_error": upload_error,
        },
    )


@router.post("/upload")
async def upload_file(
    file: UploadFile, team: CurrentTeam = Depends(require_team)
):
    assert_action_allowed("upload_file")

    kind = _kind_for_content_type(file.content_type or "")
    if kind is None:
        return RedirectResponse(url="/files?upload_error=type", status_code=303)

    data = await file.read()
    if len(data) > MAX_FILE_SIZE_BYTES:
        return RedirectResponse(url="/files?upload_error=size", status_code=303)

    moderation_flag = False
    moderation_category = None
    if kind == "image":
        precheck = await precheck_image(data, file.content_type)
        if precheck.flagged:
            # Rejected outright, never stored — see ImagePrecheckResult.flagged's
            # docstring for why this fails closed instead of flagging-but-allowing. A
            # genuine safety concern (not just an age-inappropriate content_flag) still
            # pages the instructor in real time, same urgency as a text-based crisis
            # disclosure — there's no stored record to review later otherwise, since the
            # image itself is never kept.
            if precheck.safety_category != "none":
                await notify_escalation(team.team_id, precheck.safety_category, "image-upload")
            return RedirectResponse(url="/files?upload_error=rejected", status_code=303)

    storage_key = new_storage_key()
    await upload_bytes(storage_key, data, file.content_type)

    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        await conn.execute(
            "INSERT INTO team_files (cohort_id, team_id, filename, content_type, size_bytes, "
            "storage_key, kind, moderation_flag, moderation_category) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                team.cohort_id,
                team.team_id,
                file.filename or "untitled",
                file.content_type,
                len(data),
                storage_key,
                kind,
                moderation_flag,
                moderation_category,
            ),
        )

    return RedirectResponse(url="/files", status_code=303)


@router.get("/{file_id}/download")
async def download_file(file_id: str, team: CurrentTeam = Depends(require_team)):
    async with tenant_connection(team.cohort_id, team.team_id) as conn:
        row = await (
            await conn.execute(
                "SELECT filename, content_type, storage_key FROM team_files "
                "WHERE id = %s AND cohort_id = %s AND team_id = %s",
                (file_id, team.cohort_id, team.team_id),
            )
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="No such file")

    filename, content_type, storage_key = row
    data = await download_bytes(storage_key)
    return Response(
        content=data,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
