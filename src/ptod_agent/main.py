import asyncio
import hmac
import time
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from ptod_agent.config import get_settings
from ptod_agent.platforms import gfg_client, leetcode_client, token_health, tuf_client
from ptod_agent.runtime import dry_run_override, send_notification

PlatformName = Literal["leetcode", "gfg", "tuf"]

app = FastAPI(title="PTOD-Agent", version="0.1.0")
_run_lock = asyncio.Lock()


class RunRequest(BaseModel):
    platforms: list[PlatformName] = Field(default_factory=lambda: ["leetcode", "gfg", "tuf"])
    dry_run: bool | None = None


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/tokens/status")
async def tokens_status(x_agent_secret: str | None = Header(default=None)) -> dict:
    settings = get_settings()
    if not settings.agent_secret:
        raise HTTPException(status_code=500, detail="AGENT_SECRET is not configured")
    if not x_agent_secret or not hmac.compare_digest(x_agent_secret, settings.agent_secret):
        raise HTTPException(status_code=401, detail="Invalid agent secret")
    return await token_health.check_all_tokens(settings)


@app.get("/potd/{platform}")
async def get_potd(platform: PlatformName) -> dict:
    settings = get_settings()
    try:
        if platform == "leetcode":
            return await leetcode_client.fetch_daily_problem(timeout=settings.http_timeout_seconds)
        if platform == "gfg":
            return await gfg_client.fetch_daily_problem(timeout=settings.http_timeout_seconds)
        return await tuf_client.fetch_daily_problem(timeout=settings.http_timeout_seconds)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/run")
async def run_agent(
    payload: RunRequest | None = None,
    x_agent_secret: str | None = Header(default=None),
) -> dict:
    settings = get_settings()
    if not settings.agent_secret:
        raise HTTPException(status_code=500, detail="AGENT_SECRET is not configured")
    if not x_agent_secret or not hmac.compare_digest(x_agent_secret, settings.agent_secret):
        raise HTTPException(status_code=401, detail="Invalid agent secret")
    if _run_lock.locked():
        raise HTTPException(status_code=409, detail="A run is already in progress")

    req = payload or RunRequest()
    dry_run = settings.dry_run if req.dry_run is None else req.dry_run

    async with _run_lock:
        from ptod_agent.agent import run_potd_agent_async

        started = time.perf_counter()
        token = dry_run_override.set(dry_run)
        try:
            result = await run_potd_agent_async(settings, req.platforms)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            dry_run_override.reset(token)
        elapsed_ms = int((time.perf_counter() - started) * 1000)

    if settings.notify_webhook_url:
        await send_notification(settings.notify_webhook_url, result["results"], dry_run)

    return {
        "dry_run": dry_run,
        "platforms": req.platforms,
        "elapsed_ms": elapsed_ms,
        "results": result["results"],
    }
