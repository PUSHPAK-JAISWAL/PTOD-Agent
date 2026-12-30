import json

from langchain_core.tools import tool

from ptod_agent.config import get_settings
from ptod_agent.platforms import leetcode_client
from ptod_agent.runtime import effective_dry_run


@tool
async def get_leetcode_potd() -> str:
    """Fetch today's LeetCode Problem of the Day metadata, statement, and Python3 starter code."""
    settings = get_settings()
    try:
        data = await leetcode_client.fetch_daily_problem(timeout=settings.http_timeout_seconds)
        return json.dumps(data)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"platform": "leetcode", "status": "error", "error": str(exc)})


@tool
async def submit_leetcode_potd(slug: str, question_id: str, code: str) -> str:
    """Submit a Python3 solution for today's LeetCode POTD. Respects DRY_RUN and auth settings."""
    settings = get_settings()
    try:
        result = await leetcode_client.submit_solution(
            slug=slug,
            question_id=question_id,
            code=code,
            session=settings.leetcode_session,
            csrftoken=settings.leetcode_csrftoken,
            dry_run=effective_dry_run(settings.dry_run),
            timeout=settings.http_timeout_seconds,
        )
        return json.dumps(result)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"platform": "leetcode", "slug": slug, "status": "error", "error": str(exc)})
