from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.db import close_pools
from app.killswitch import KillSwitchError
from app.routers import admin, chat, files, team_auth
from app.templates import templates


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await close_pools()


app = FastAPI(title="AIXUS Youth Assistant", lifespan=lifespan)

static_dir = Path(__file__).resolve().parent.parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

app.include_router(team_auth.router)
app.include_router(admin.router)
app.include_router(chat.router)
app.include_router(files.router)


@app.exception_handler(KillSwitchError)
async def kill_switch_handler(request: Request, exc: KillSwitchError) -> HTMLResponse:
    return HTMLResponse(
        f"<p>This action is temporarily paused: {exc}</p>", status_code=503
    )


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "home.html", {})
