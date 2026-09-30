from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import close_pools


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await close_pools()


app = FastAPI(title="AIXUS Youth Assistant", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
