import asyncio
import json
import re

import httpx
from bs4 import BeautifulSoup

from ptod_agent.runtime import BROWSER_HEADERS, html_to_text

POTD_URL = "https://www.geeksforgeeks.org/problem-of-the-day"
POTD_API_URL = "https://practiceapi.geeksforgeeks.org/api/vr/problems-of-day/problem/today/"
PROBLEM_API_URL = "https://practiceapi.geeksforgeeks.org/api/vr/problems/{slug}/"
METAINFO_URL = "https://practiceapi.geeksforgeeks.org/api/latest/problems/{slug}/metainfo/?slim=1"
SUBMIT_URL = "https://practiceapiorigin.geeksforgeeks.org/api/latest/problems/{slug}/submit/compile/"
POLL_URL = "https://practiceapiorigin.geeksforgeeks.org/api/latest/problems/submission/submit/result/"
PROBLEM_LINK_RE = re.compile(r"https?://(?:www\.|practice\.)?geeksforgeeks\.org/problems/([a-z0-9-]+)/\d+")
REL_PROBLEM_RE = re.compile(r"^/problems/([a-z0-9-]+)/\d+")


def _extract_next_data(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return {}
    try:
        return json.loads(script.string)
    except json.JSONDecodeError:
        return {}


def _find_slug_from_html(html: str) -> tuple[str, str]:
    next_data = _extract_next_data(html)
    serialized = json.dumps(next_data)
    match = PROBLEM_LINK_RE.search(serialized)
    if match:
        return match.group(1), f"https://www.geeksforgeeks.org/problems/{match.group(1)}/1"

    soup = BeautifulSoup(html, "html.parser")
    for link in soup.find_all("a", href=True):
        href = link["href"]
        abs_match = PROBLEM_LINK_RE.search(href)
        if abs_match:
            return abs_match.group(1), f"https://www.geeksforgeeks.org/problems/{abs_match.group(1)}/1"
        rel_match = REL_PROBLEM_RE.match(href)
        if rel_match:
            return rel_match.group(1), f"https://www.geeksforgeeks.org/problems/{rel_match.group(1)}/1"
    raise ValueError("Could not locate today's GFG POTD problem link")


def _pick_python_entry(mapping: dict) -> str:
    for key in ("python3", "Python3", "python"):
        entry = mapping.get(key)
        if isinstance(entry, str) and entry.strip():
            return entry
        if isinstance(entry, dict):
            code = entry.get("user_code") or entry.get("initial_code") or ""
            if isinstance(code, str) and code.strip():
                return code
    return ""


def _extract_python_code(prob_data: dict) -> str:
    extra = prob_data.get("extra")
    if isinstance(extra, dict):
        initial_funcs = extra.get("initial_user_func")
        if isinstance(initial_funcs, dict):
            code = _pick_python_entry(initial_funcs)
            if code:
                return code

    for field in ("user_code", "initial_user_func", "code"):
        raw = prob_data.get(field)
        if isinstance(raw, dict):
            code = _pick_python_entry(raw)
            if code:
                return code
        elif isinstance(raw, str) and raw.strip():
            return raw
    return ""


def _extract_slug_from_url(problem_url: str) -> tuple[str, str]:
    match = PROBLEM_LINK_RE.search(problem_url)
    if match:
        slug = match.group(1)
        return slug, f"https://www.geeksforgeeks.org/problems/{slug}/1"
    return "", ""


def _clean_statement(raw_html: str) -> str:
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup.find_all(["script", "style", "nav", "footer", "button"]):
        tag.decompose()
    return html_to_text(str(soup))


async def _fetch_today_meta(client: httpx.AsyncClient) -> tuple[str, str, str, str]:
    try:
        api_resp = await client.get(POTD_API_URL)
        if api_resp.status_code == 200:
            body = api_resp.json()
            problem_url = str(body.get("problem_url") or "")
            slug, url = _extract_slug_from_url(problem_url)
            if slug:
                return slug, url, str(body.get("problem_name") or ""), str(body.get("difficulty") or "")
    except (httpx.HTTPError, ValueError):
        pass

    listing = await client.get(POTD_URL)
    listing.raise_for_status()
    slug, url = _find_slug_from_html(listing.text)
    return slug, url, "", ""


async def fetch_daily_problem(timeout: float = 30.0) -> dict:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=BROWSER_HEADERS) as client:
        slug, url, api_title, api_difficulty = await _fetch_today_meta(client)

        prob_data: dict = {}
        meta_data: dict = {}
        prob_html = ""

        prob_resp = await client.get(url)
        if prob_resp.status_code == 200:
            prob_html = prob_resp.text
            next_data = _extract_next_data(prob_html)
            all_data = (
                (((next_data.get("props") or {}).get("pageProps") or {}).get("initialState") or {})
                .get("problemData", {})
                .get("allData", {})
            )
            prob_data = all_data.get("probData") or {}
            meta_data = all_data.get("metaData") or {}

        if not prob_data:
            try:
                api_prob = await client.get(PROBLEM_API_URL.format(slug=slug))
                if api_prob.status_code == 200:
                    results = api_prob.json().get("results")
                    if isinstance(results, dict):
                        prob_data = results
            except (httpx.HTTPError, ValueError):
                pass

        starter_code = _extract_python_code(prob_data)

        if not prob_data or not starter_code:
            try:
                meta_resp = await client.get(METAINFO_URL.format(slug=slug))
                if meta_resp.status_code == 200:
                    meta_results = meta_resp.json().get("results")
                    if isinstance(meta_results, dict):
                        meta_data = meta_results
                        if not starter_code:
                            starter_code = _extract_python_code(meta_results)
            except (httpx.HTTPError, ValueError):
                pass

        title = (
            prob_data.get("problem_name")
            or meta_data.get("problem_name")
            or api_title
            or slug.replace("-", " ").title()
        )
        raw_question = prob_data.get("problem_question") or prob_data.get("question") or ""
        statement = _clean_statement(raw_question)
        difficulty = prob_data.get("difficulty") or meta_data.get("difficulty") or api_difficulty or ""

        if not statement and prob_html:
            soup = BeautifulSoup(prob_html, "html.parser")
            main_block = soup.find("main") or soup.body
            statement = _clean_statement(str(main_block))[:4000] if main_block else ""

        problem_id = str(prob_data.get("id") or meta_data.get("id") or "")

        return {
            "platform": "gfg",
            "problem_id": problem_id,
            "title": str(title).strip(),
            "slug": slug,
            "difficulty": str(difficulty).strip(),
            "url": url,
            "statement": statement,
            "starter_code": starter_code,
            "language": "Python3",
        }


def _is_challenge_html(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in ("just a moment", "cf-chl", "turnstile"))


def _auth_expired(slug: str, http_status: int) -> dict:
    return {
        "platform": "gfg",
        "slug": slug,
        "status": "auth_expired",
        "action_required": "Refresh GFG_COOKIE via: uv run python scripts/update_tokens.py --sync-render",
        "http_status": http_status,
        "submitted": False,
    }


async def submit_solution(
    slug: str,
    code: str,
    problem_id: str = "",
    cookie: str = "",
    dry_run: bool = True,
    timeout: float = 30.0,
) -> dict:
    if dry_run:
        return {"platform": "gfg", "slug": slug, "status": "dry_run", "submitted": False, "code": code}
    if not cookie:
        return {
            "platform": "gfg",
            "slug": slug,
            "status": "missing_credentials",
            "action_required": "Set GFG_COOKIE via: uv run python scripts/update_tokens.py --sync-render",
            "submitted": False,
            "code": code,
        }
    if not problem_id:
        return {
            "platform": "gfg",
            "slug": slug,
            "status": "missing_problem_id",
            "action_required": "GFG numeric problem_id (pid) is required to poll submission results.",
            "submitted": False,
        }

    headers = {
        **BROWSER_HEADERS,
        "Origin": "https://www.geeksforgeeks.org",
        "Referer": "https://www.geeksforgeeks.org/",
        "Cookie": cookie,
    }
    submit_form = {
        "source": (None, "https://www.geeksforgeeks.org"),
        "request_type": (None, "solutionCheck"),
        "userCode": (None, code),
        "language": (None, "python3"),
    }

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.post(SUBMIT_URL.format(slug=slug), headers=headers, files=submit_form)
        if resp.status_code in (401, 403):
            return _auth_expired(slug, resp.status_code)
        try:
            body = resp.json()
        except json.JSONDecodeError:
            if _is_challenge_html(resp.text):
                return {
                    "platform": "gfg",
                    "slug": slug,
                    "status": "blocked_by_challenge",
                    "action_required": "Refresh GFG_COOKIE via: uv run python scripts/update_tokens.py --sync-render",
                    "http_status": resp.status_code,
                    "submitted": False,
                }
            return {
                "platform": "gfg",
                "slug": slug,
                "status": "unexpected_non_json_response",
                "http_status": resp.status_code,
                "submitted": False,
            }

        results = body.get("results") or {}
        submission_id = results.get("submission_id")
        if not submission_id:
            return {
                "platform": "gfg",
                "slug": slug,
                "status": "submit_error",
                "http_status": resp.status_code,
                "detail": body.get("errorMessage") or body,
                "submitted": False,
            }

        poll_form = {
            "sub_id": (None, str(submission_id)),
            "sub_type": (None, "solutionCheck"),
            "pid": (None, str(problem_id)),
        }
        for _ in range(15):
            await asyncio.sleep(1.5)
            poll_resp = await client.post(POLL_URL, headers=headers, files=poll_form)
            if poll_resp.status_code in (401, 403):
                return _auth_expired(slug, poll_resp.status_code)
            if poll_resp.status_code != 200:
                continue
            try:
                result = poll_resp.json()
            except json.JSONDecodeError:
                continue
            status = str(result.get("status") or "")
            view_mode = str(result.get("view_mode") or "")
            if status in ("PICKED", "QUEUED", ""):
                continue
            if status == "calculated" and view_mode == "correct":
                continue
            msg = result.get("message")
            msg_error = msg.get("error") if isinstance(msg, dict) else (msg if isinstance(msg, str) else None)
            if status == "SUCCESS" and view_mode == "correct" and not msg_error:
                verdict = "Accepted"
            elif msg_error:
                verdict = str(msg_error)
            else:
                verdict = status
            return {
                "platform": "gfg",
                "slug": slug,
                "submission_id": str(submission_id),
                "status": verdict,
                "judge_status": status,
                "view_mode": view_mode,
                "error_message": str(msg_error) if msg_error else None,
                "constraint_failures": result.get("constraint_failures"),
                "submitted": True,
            }

        return {
            "platform": "gfg",
            "slug": slug,
            "submission_id": str(submission_id),
            "status": "pending_timeout",
            "submitted": True,
        }
