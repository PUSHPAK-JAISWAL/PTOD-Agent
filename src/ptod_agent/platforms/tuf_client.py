import asyncio
import json
import re
import uuid

import httpx
from bs4 import BeautifulSoup

from ptod_agent.runtime import BROWSER_HEADERS, html_to_text

POTD_URL = "https://takeuforward.org/potd"
PRACTICE_PREFIX = "https://takeuforward.org/practice/dsa/"
SUBMIT_URL = "https://backend-go.takeuforward.org/api/v1/plus/judge/submit"
POLL_URL = "https://backend-go.takeuforward.org/api/v2/plus/judge/check-submit"
DSA_LINK_RE = re.compile(r"/practice/dsa/([a-z0-9-]+)")
PROBLEM_ID_RE = re.compile(r'\\?"problemId\\?"\s*:\s*\\?"?(\d+)\\?"?')
INITIAL_ID_RE = re.compile(r'\\?"initialProblemData\\?"\s*:\s*\{.{0,400}?\\?"id\\?"\s*:\s*\\?"?(\d+)\\?"?', re.DOTALL)


def _extract_next_data(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return {}
    try:
        return json.loads(script.string)
    except json.JSONDecodeError:
        return {}


TODAY_POTD_KEY_RE = re.compile(r'\\?"potd\\?"\s*,\s*\\?"today\\?"\s*,\s*\\?"dsa\\?"')
TODAY_TRACK_PROBLEM_RE = re.compile(
    r'"problemId"\s*:\s*"?(\d+)"?.*?"slug"\s*:\s*"([a-z0-9-]+)"', re.DOTALL
)
TODAY_TRACK_SLUG_FIRST_RE = re.compile(
    r'"slug"\s*:\s*"([a-z0-9-]+)".*?"problemId"\s*:\s*"?(\d+)"?', re.DOTALL
)


def _find_today_potd_from_html(html: str) -> tuple[str, str, str]:
    normalized = html.replace(r'\"', '"').replace(r"\\", "\\")
    idx = normalized.find('"queryKey":["potd","today","dsa"]')
    if idx != -1:
        start = max(0, idx - 8000)
        chunk = normalized[start : idx + 200]
        tracks_idx = chunk.rfind('"tracks":[')
        window = chunk[tracks_idx:] if tracks_idx != -1 else chunk
        match = TODAY_TRACK_PROBLEM_RE.search(window)
        if match:
            pid, slug = match.group(1), match.group(2)
            return slug, f"{PRACTICE_PREFIX}{slug}", pid
        alt = TODAY_TRACK_SLUG_FIRST_RE.search(window)
        if alt:
            slug, pid = alt.group(1), alt.group(2)
            return slug, f"{PRACTICE_PREFIX}{slug}", pid

    slug, url = _find_slug_from_html(html)
    return slug, url, ""


def _find_slug_from_html(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.find_all("a", href=True):
        match = DSA_LINK_RE.search(link["href"])
        if match:
            slug = match.group(1)
            return slug, f"{PRACTICE_PREFIX}{slug}"

    match = DSA_LINK_RE.search(html)
    if match:
        slug = match.group(1)
        return slug, f"{PRACTICE_PREFIX}{slug}"
    raise ValueError("Could not locate today's TUF POTD problem link")


STARTER_MAP_RE = re.compile(r'\\?"starterCodeByLanguage\\?"\s*:\s*\{', re.DOTALL)
PY_VALUE_RE = re.compile(r'"(?:python3|python)"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _extract_python_starter(text: str) -> str:
    map_match = STARTER_MAP_RE.search(text)
    if map_match:
        window = text[map_match.start() : map_match.start() + 8000]
        normalized = window.replace(r'\"', '"').replace(r"\\", "\\")
        py_match = PY_VALUE_RE.search(normalized)
        if py_match:
            try:
                return json.loads(f'"{py_match.group(1)}"')
            except json.JSONDecodeError:
                return py_match.group(1).replace(r"\n", "\n").replace(r"\t", "\t")

    match = re.search(r"class Solution:\s+def\s+[a-zA-Z0-9_]+\([^)]*\):", text)
    return match.group(0) if match else ""


def _clean_statement(raw_html: str, title: str) -> str:
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup.find_all(["script", "style", "nav", "footer", "button"]):
        tag.decompose()
    lines = [line.strip() for line in html_to_text(str(soup)).splitlines() if line.strip()]
    cleaned: list[str] = []
    skip_promo = False
    norm_title = " ".join(title.split()).lower()
    for line in lines:
        low = line.lower()
        if low == "fun facts" or low.startswith("fun fact "):
            break
        if "still unsure what the problem is asking" in low:
            skip_promo = True
            continue
        if skip_promo:
            if low == "explain problem":
                skip_promo = False
            continue
        if low in ("companies", "explain problem"):
            continue
        if not cleaned and " ".join(line.split()).lower() == norm_title:
            continue
        cleaned.append(line)
    return "\n".join(cleaned)[:4000]


def _extract_problem_id(text: str) -> str:
    match = PROBLEM_ID_RE.search(text)
    if match:
        return match.group(1)
    init_match = INITIAL_ID_RE.search(text)
    if init_match:
        return init_match.group(1)
    return ""


async def fetch_daily_problem(timeout: float = 30.0) -> dict:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=BROWSER_HEADERS) as client:
        listing = await client.get(POTD_URL)
        listing.raise_for_status()
        slug, url, listing_pid = _find_today_potd_from_html(listing.text)

        prob_resp = await client.get(url)
        prob_resp.raise_for_status()
        next_data = _extract_next_data(prob_resp.text)

        soup = BeautifulSoup(prob_resp.text, "html.parser")
        heading = soup.find("h1")
        raw_title = heading.get_text(" ", strip=True) if heading else slug.replace("-", " ").title()
        title = " ".join(raw_title.split())
        main_block = soup.find("main") or soup.body
        statement = _clean_statement(str(main_block), title) if main_block else ""
        starter_code = _extract_python_starter(prob_resp.text)
        problem_id = listing_pid or _extract_problem_id(prob_resp.text)

        if (not starter_code or not problem_id) and next_data:
            serialized = json.dumps(next_data)
            if not starter_code:
                code_match = _extract_python_starter(serialized)
                if code_match:
                    starter_code = code_match
            if not problem_id:
                problem_id = _extract_problem_id(serialized)

        return {
            "platform": "tuf",
            "problem_id": problem_id,
            "title": title,
            "slug": slug,
            "url": url,
            "statement": statement,
            "starter_code": starter_code,
            "language": "Python",
        }


def _auth_expired(slug: str, http_status: int) -> dict:
    return {
        "platform": "tuf",
        "slug": slug,
        "status": "auth_expired",
        "action_required": "Refresh TUF_COOKIE via: uv run python scripts/update_tokens.py --sync-render",
        "http_status": http_status,
        "submitted": False,
    }


def _is_challenge_html(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in ("just a moment", "cf-chl", "turnstile"))


async def submit_solution(
    slug: str,
    code: str,
    problem_id: str = "",
    cookie: str = "",
    token: str = "",
    dry_run: bool = True,
    timeout: float = 30.0,
) -> dict:
    if dry_run:
        return {"platform": "tuf", "slug": slug, "status": "dry_run", "submitted": False, "code": code}
    if not cookie and not token:
        return {
            "platform": "tuf",
            "slug": slug,
            "status": "missing_credentials",
            "action_required": "Set TUF_COOKIE or TUF_TOKEN via: uv run python scripts/update_tokens.py --sync-render",
            "submitted": False,
            "code": code,
        }
    if not problem_id:
        return {
            "platform": "tuf",
            "slug": slug,
            "status": "missing_problem_id",
            "action_required": "TUF problem_id is required by /api/v1/plus/judge/submit.",
            "submitted": False,
        }

    headers = {
        **BROWSER_HEADERS,
        "Content-Type": "application/json",
        "Origin": "https://takeuforward.org",
        "Referer": f"https://takeuforward.org/practice/dsa/{slug}",
        "Idempotency-Key": str(uuid.uuid4()),
        "x-extra-info-6": "Asia/Kolkata",
    }
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["Authorization"] = f"Bearer {token}"

    payload = {
        "usercode": code,
        "problem_id": str(problem_id),
        "language": "python",
        "mode": "dsa_practice",
        "slug": slug,
    }

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.post(SUBMIT_URL, headers=headers, json=payload)
        if resp.status_code in (401, 403):
            return _auth_expired(slug, resp.status_code)
        try:
            body = resp.json()
        except json.JSONDecodeError:
            if _is_challenge_html(resp.text):
                return {
                    "platform": "tuf",
                    "slug": slug,
                    "status": "blocked_by_challenge",
                    "action_required": "Refresh TUF_COOKIE via: uv run python scripts/update_tokens.py --sync-render",
                    "http_status": resp.status_code,
                    "submitted": False,
                }
            return {
                "platform": "tuf",
                "slug": slug,
                "status": "unexpected_non_json_response",
                "http_status": resp.status_code,
                "submitted": False,
            }

        data = body.get("data") or {}
        submission_id = data.get("submission_id")
        if not body.get("success") or not submission_id:
            return {
                "platform": "tuf",
                "slug": slug,
                "status": "submit_error",
                "http_status": resp.status_code,
                "detail": body.get("message") or body,
                "submitted": False,
            }

        params = {"submission_id": str(submission_id), "slug": slug, "language": "python"}
        poll_headers = {k: v for k, v in headers.items() if k != "Idempotency-Key"}
        await asyncio.sleep(1.0)
        for _ in range(30):
            poll_resp = await client.get(POLL_URL, headers=poll_headers, params=params)
            if poll_resp.status_code in (401, 403):
                return _auth_expired(slug, poll_resp.status_code)
            if poll_resp.status_code == 200:
                try:
                    result = poll_resp.json()
                except json.JSONDecodeError:
                    result = {}
                r_data = result.get("data") or {}
                if r_data.get("completed") is True:
                    return {
                        "platform": "tuf",
                        "slug": slug,
                        "submission_id": str(submission_id),
                        "status": str(r_data.get("status") or "completed"),
                        "passed_test_cases": r_data.get("passed_test_cases"),
                        "total_test_cases": r_data.get("total_test_cases"),
                        "runtime": r_data.get("time"),
                        "memory": r_data.get("memory"),
                        "error_message": r_data.get("error_message"),
                        "submitted": True,
                    }
            await asyncio.sleep(0.75)

        return {
            "platform": "tuf",
            "slug": slug,
            "submission_id": str(submission_id),
            "status": "pending_timeout",
            "submitted": True,
        }
