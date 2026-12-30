import asyncio
import datetime as dt
import json

import httpx

from ptod_agent.runtime import BROWSER_HEADERS, html_to_text

GRAPHQL_URL = "https://leetcode.com/graphql/"

DAILY_QUERY = """
query questionOfToday {
  activeDailyCodingChallengeQuestion {
    date
    link
    question {
      questionId
      questionFrontendId
      title
      titleSlug
      difficulty
      isPaidOnly
      content
      exampleTestcaseList
      codeSnippets {
        lang
        langSlug
        code
      }
    }
  }
}
"""

RECORDS_QUERY = """
query dailyCodingQuestionRecords($year: Int!, $month: Int!) {
  dailyCodingChallengeV2(year: $year, month: $month) {
    challenges {
      date
      link
      question {
        questionFrontendId
        title
        titleSlug
      }
    }
  }
}
"""

QUESTION_QUERY = """
query questionData($titleSlug: String!) {
  question(titleSlug: $titleSlug) {
    questionId
    questionFrontendId
    title
    titleSlug
    difficulty
    isPaidOnly
    content
    exampleTestcaseList
    codeSnippets {
      lang
      langSlug
      code
    }
  }
}
"""


def _pick_python_snippet(snippets: list[dict] | None) -> str:
    if not snippets:
        return ""
    for target in ("python3", "python"):
        for item in snippets:
            if item.get("langSlug") == target:
                return item.get("code") or ""
    return ""


def _base_headers(slug: str = "", csrftoken: str = "", session: str = "") -> dict[str, str]:
    headers = {
        **BROWSER_HEADERS,
        "Content-Type": "application/json",
        "Origin": "https://leetcode.com",
        "Referer": f"https://leetcode.com/problems/{slug}/" if slug else "https://leetcode.com/problemset/",
    }
    cookies = []
    if csrftoken:
        headers["x-csrftoken"] = csrftoken
        cookies.append(f"csrftoken={csrftoken}")
    if session:
        cookies.append(f"LEETCODE_SESSION={session}")
    if cookies:
        headers["Cookie"] = "; ".join(cookies)
    return headers


def _format_problem(date_str: str, link: str, q: dict) -> dict:
    slug = q.get("titleSlug", "")
    url = f"https://leetcode.com{link}" if link.startswith("/") else f"https://leetcode.com/problems/{slug}/"
    return {
        "platform": "leetcode",
        "date": date_str,
        "question_id": str(q.get("questionId", "")),
        "frontend_id": str(q.get("questionFrontendId", "")),
        "title": q.get("title", ""),
        "slug": slug,
        "difficulty": q.get("difficulty", ""),
        "is_paid_only": bool(q.get("isPaidOnly", False)),
        "url": url,
        "statement": html_to_text(q.get("content") or ""),
        "example_testcases": q.get("exampleTestcaseList") or [],
        "starter_code": _pick_python_snippet(q.get("codeSnippets")),
    }


async def fetch_daily_problem(timeout: float = 30.0) -> dict:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.post(
            GRAPHQL_URL,
            headers=_base_headers(),
            json={"operationName": "questionOfToday", "variables": {}, "query": DAILY_QUERY},
        )
        resp.raise_for_status()
        data = resp.json()
        active = (data.get("data") or {}).get("activeDailyCodingChallengeQuestion")
        if active and active.get("question"):
            return _format_problem(active.get("date", ""), active.get("link", ""), active["question"])

        today = dt.datetime.now(dt.UTC).date()
        rec_resp = await client.post(
            GRAPHQL_URL,
            headers=_base_headers(),
            json={
                "operationName": "dailyCodingQuestionRecords",
                "variables": {"year": today.year, "month": today.month},
                "query": RECORDS_QUERY,
            },
        )
        rec_resp.raise_for_status()
        challenges = (
            ((rec_resp.json().get("data") or {}).get("dailyCodingChallengeV2") or {}).get("challenges") or []
        )
        if not challenges:
            raise ValueError("No LeetCode daily challenge found")
        target = next((c for c in challenges if c.get("date") == today.isoformat()), challenges[-1])
        slug = target["question"]["titleSlug"]

        q_resp = await client.post(
            GRAPHQL_URL,
            headers=_base_headers(slug=slug),
            json={"operationName": "questionData", "variables": {"titleSlug": slug}, "query": QUESTION_QUERY},
        )
        q_resp.raise_for_status()
        q = (q_resp.json().get("data") or {}).get("question")
        if not q:
            raise ValueError(f"Failed to load LeetCode question details for {slug}")
        return _format_problem(target.get("date", today.isoformat()), target.get("link", ""), q)


CHALLENGE_MARKERS = ("just a moment", "cf-chl", "turnstile")
UPDATE_TOKENS_CMD = "uv run python scripts/update_tokens.py --sync-render"
AUTH_REFRESH_MSG = f"Refresh LEETCODE_SESSION and LEETCODE_CSRFTOKEN via: {UPDATE_TOKENS_CMD}"


def _is_challenge_html(body: str) -> bool:
    low = (body or "").lower()
    return any(marker in low for marker in CHALLENGE_MARKERS)


async def submit_solution(
    slug: str,
    question_id: str,
    code: str,
    session: str = "",
    csrftoken: str = "",
    dry_run: bool = True,
    timeout: float = 30.0,
) -> dict:
    if dry_run:
        return {"platform": "leetcode", "slug": slug, "status": "dry_run", "submitted": False, "code": code}
    if not session or not csrftoken:
        return {
            "platform": "leetcode",
            "slug": slug,
            "status": "missing_credentials",
            "action_required": f"Set LEETCODE_SESSION and LEETCODE_CSRFTOKEN via: {UPDATE_TOKENS_CMD}",
            "submitted": False,
            "code": code,
        }

    submit_url = f"https://leetcode.com/problems/{slug}/submit/"
    headers = _base_headers(slug=slug, csrftoken=csrftoken, session=session)
    payload = {"question_id": str(question_id), "lang": "python3", "typed_code": code}

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.post(submit_url, headers=headers, json=payload)
        if resp.status_code in (401, 403):
            return {
                "platform": "leetcode",
                "slug": slug,
                "status": "auth_expired",
                "action_required": AUTH_REFRESH_MSG,
                "http_status": resp.status_code,
                "submitted": False,
            }
        try:
            body = resp.json()
        except json.JSONDecodeError:
            if _is_challenge_html(resp.text):
                return {
                    "platform": "leetcode",
                    "slug": slug,
                    "status": "blocked_by_challenge",
                    "action_required": f"LeetCode returned a Cloudflare challenge; refresh cookies via: {UPDATE_TOKENS_CMD}",
                    "http_status": resp.status_code,
                    "submitted": False,
                }
            return {
                "platform": "leetcode",
                "slug": slug,
                "status": "unexpected_non_json_response",
                "http_status": resp.status_code,
                "submitted": False,
            }

        submission_id = body.get("submission_id")
        if not submission_id:
            return {
                "platform": "leetcode",
                "slug": slug,
                "status": "submit_error",
                "http_status": resp.status_code,
                "detail": body,
                "submitted": False,
            }

        check_url = f"https://leetcode.com/submissions/detail/{submission_id}/check/"
        for _ in range(15):
            await asyncio.sleep(1.5)
            check_resp = await client.get(check_url, headers=headers)
            if check_resp.status_code in (401, 403):
                return {
                    "platform": "leetcode",
                    "slug": slug,
                    "status": "auth_expired",
                    "action_required": AUTH_REFRESH_MSG,
                    "http_status": check_resp.status_code,
                    "submitted": False,
                }
            if check_resp.status_code != 200:
                continue
            result = check_resp.json()
            if result.get("state") == "SUCCESS":
                return {
                    "platform": "leetcode",
                    "slug": slug,
                    "submission_id": submission_id,
                    "status": result.get("status_msg", "SUCCESS"),
                    "runtime": result.get("status_runtime"),
                    "memory": result.get("status_memory"),
                    "submitted": True,
                }

        return {
            "platform": "leetcode",
            "slug": slug,
            "submission_id": submission_id,
            "status": "pending_timeout",
            "submitted": True,
        }
