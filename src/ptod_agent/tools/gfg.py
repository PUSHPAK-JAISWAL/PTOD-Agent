import json

from langchain_core.tools import tool

from ptod_agent.config import get_settings
from ptod_agent.platforms import gfg_client
from ptod_agent.runtime import effective_dry_run


@tool
async def get_gfg_potd() -> str:
    """Fetch today's GeeksforGeeks Problem of the Day metadata, statement, and Python3 starter code."""
    settings = get_settings()
    try:
        data = await gfg_client.fetch_daily_problem(timeout=settings.http_timeout_seconds)
        return json.dumps(data)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"platform": "gfg", "status": "error", "error": str(exc)})


@tool
async def submit_gfg_potd(slug: str, code: str, problem_id: str = "") -> str:
    """Submit a Python3 solution for today's GeeksforGeeks POTD. Respects DRY_RUN and auth settings."""
    settings = get_settings()
    try:
        result = await gfg_client.submit_solution(
            slug=slug,
            code=code,
            problem_id=problem_id,
            cookie=settings.gfg_cookie,
            dry_run=effective_dry_run(settings.dry_run),
            timeout=settings.http_timeout_seconds,
        )
        return json.dumps(result)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"platform": "gfg", "slug": slug, "status": "error", "error": str(exc)})
