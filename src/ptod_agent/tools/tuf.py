import json

from langchain_core.tools import tool

from ptod_agent.config import get_settings
from ptod_agent.platforms import tuf_client
from ptod_agent.runtime import effective_dry_run


@tool
async def get_tuf_potd() -> str:
    """Fetch today's takeUforward Problem of the Day metadata, statement, and Python starter code."""
    settings = get_settings()
    try:
        data = await tuf_client.fetch_daily_problem(timeout=settings.http_timeout_seconds)
        return json.dumps(data)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"platform": "tuf", "status": "error", "error": str(exc)})


@tool
async def submit_tuf_potd(slug: str, code: str, problem_id: str = "") -> str:
    """Submit a Python solution for today's takeUforward POTD. Respects DRY_RUN and auth settings."""
    settings = get_settings()
    try:
        result = await tuf_client.submit_solution(
            slug=slug,
            code=code,
            problem_id=problem_id,
            cookie=settings.tuf_cookie,
            token=settings.tuf_token,
            dry_run=effective_dry_run(settings.dry_run),
            timeout=settings.http_timeout_seconds,
        )
        return json.dumps(result)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"platform": "tuf", "slug": slug, "status": "error", "error": str(exc)})
