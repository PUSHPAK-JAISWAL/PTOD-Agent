import asyncio
import datetime as dt

import httpx

from ptod_agent.config import Settings
from ptod_agent.runtime import BROWSER_HEADERS

LEETCODE_GRAPHQL_URL = "https://leetcode.com/graphql/"
TUF_AUTH_ME_URL = "https://backend-go.takeuforward.org/api/v1/auth/me"
GFG_AUTH_CHECK_URL = "https://practiceapiorigin.geeksforgeeks.org/api/latest/problems/card-rotation5834/submit/compile/"


async def _check_leetcode(client: httpx.AsyncClient, session: str, csrftoken: str) -> dict:
    if not session or not csrftoken:
        return {"platform": "leetcode", "state": "missing", "http_status": None}
    headers = {
        **BROWSER_HEADERS,
        "Content-Type": "application/json",
        "Origin": "https://leetcode.com",
        "Referer": "https://leetcode.com/",
        "x-csrftoken": csrftoken,
        "Cookie": f"LEETCODE_SESSION={session}; csrftoken={csrftoken}",
    }
    try:
        resp = await client.post(
            LEETCODE_GRAPHQL_URL,
            headers=headers,
            json={"query": "{ userStatus { isSignedIn } }"},
        )
        if resp.status_code in (401, 403):
            return {"platform": "leetcode", "state": "expired", "http_status": resp.status_code}
        if resp.status_code != 200:
            return {"platform": "leetcode", "state": "error", "http_status": resp.status_code}
        signed_in = bool(((resp.json().get("data") or {}).get("userStatus") or {}).get("isSignedIn"))
        return {
            "platform": "leetcode",
            "state": "valid" if signed_in else "expired",
            "http_status": resp.status_code,
        }
    except (httpx.HTTPError, ValueError):
        return {"platform": "leetcode", "state": "error", "http_status": None}


async def _check_tuf(client: httpx.AsyncClient, cookie: str) -> dict:
    if not cookie:
        return {"platform": "tuf", "state": "missing", "http_status": None}
    headers = {
        **BROWSER_HEADERS,
        "Origin": "https://takeuforward.org",
        "Referer": "https://takeuforward.org/",
        "Cookie": cookie,
    }
    try:
        resp = await client.get(TUF_AUTH_ME_URL, headers=headers)
        if resp.status_code in (401, 403):
            return {"platform": "tuf", "state": "expired", "http_status": resp.status_code}
        if resp.status_code != 200:
            return {"platform": "tuf", "state": "error", "http_status": resp.status_code}
        body = resp.json()
        data = body.get("data") if isinstance(body, dict) else {}
        logged_in = bool((data or {}).get("logged_in"))
        return {
            "platform": "tuf",
            "state": "valid" if logged_in else "expired",
            "http_status": resp.status_code,
        }
    except (httpx.HTTPError, ValueError):
        return {"platform": "tuf", "state": "error", "http_status": None}


async def _check_gfg(client: httpx.AsyncClient, cookie: str) -> dict:
    if not cookie:
        return {"platform": "gfg", "state": "missing", "http_status": None}
    headers = {
        **BROWSER_HEADERS,
        "Origin": "https://www.geeksforgeeks.org",
        "Referer": "https://www.geeksforgeeks.org/",
        "Cookie": cookie,
    }
    try:
        resp = await client.options(GFG_AUTH_CHECK_URL, headers=headers)
        if resp.status_code in (401, 403):
            return {"platform": "gfg", "state": "expired", "http_status": resp.status_code}
        if 200 <= resp.status_code < 300:
            return {"platform": "gfg", "state": "valid", "http_status": resp.status_code}
        return {"platform": "gfg", "state": "error", "http_status": resp.status_code}
    except httpx.HTTPError:
        return {"platform": "gfg", "state": "error", "http_status": None}


async def check_all_tokens(settings: Settings) -> dict:
    async with httpx.AsyncClient(timeout=min(settings.http_timeout_seconds, 15.0), follow_redirects=True) as client:
        results = await asyncio.gather(
            _check_leetcode(client, settings.leetcode_session, settings.leetcode_csrftoken),
            _check_gfg(client, settings.gfg_cookie),
            _check_tuf(client, settings.tuf_cookie),
        )
    by_platform = {r["platform"]: r for r in results}
    expired = [r["platform"] for r in results if r["state"] == "expired"]
    missing = [r["platform"] for r in results if r["state"] == "missing"]
    return {
        "checked_at": dt.datetime.now(dt.UTC).isoformat(),
        "platforms": by_platform,
        "expired": expired,
        "missing": missing,
    }
