import json
import re

import httpx
from bs4 import BeautifulSoup

from ptod_agent.runtime import BROWSER_HEADERS, html_to_text

POTD_URL = "https://www.geeksforgeeks.org/problem-of-the-day"
METAINFO_URL = "https://practiceapi.geeksforgeeks.org/api/latest/problems/{slug}/metainfo/?slim=1"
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


def _extract_python_code(prob_data: dict) -> str:
    raw = prob_data.get("user_code") or prob_data.get("initial_user_func") or prob_data.get("code") or ""
    if isinstance(raw, dict):
        for key in ("python3", "Python3", "python"):
            if key in raw and isinstance(raw[key], str):
                return raw[key]
    if isinstance(raw, str):
        return raw
    return ""


async def fetch_daily_problem(timeout: float = 30.0) -> dict:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=BROWSER_HEADERS) as client:
        listing = await client.get(POTD_URL)
        listing.raise_for_status()
        slug, url = _find_slug_from_html(listing.text)

        prob_resp = await client.get(url)
        prob_resp.raise_for_status()
        next_data = _extract_next_data(prob_resp.text)

        all_data = (
            (((next_data.get("props") or {}).get("pageProps") or {}).get("initialState") or {})
            .get("problemData", {})
            .get("allData", {})
        )
        prob_data = all_data.get("probData") or {}
        meta_data = all_data.get("metaData") or {}

        if not prob_data:
            meta_resp = await client.get(METAINFO_URL.format(slug=slug))
            if meta_resp.status_code == 200:
                meta_data = meta_resp.json().get("results") or meta_data

        title = prob_data.get("problem_name") or meta_data.get("problem_name") or slug.replace("-", " ").title()
        statement = html_to_text(prob_data.get("problem_question") or prob_data.get("question") or "")
        difficulty = prob_data.get("difficulty") or meta_data.get("difficulty") or ""
        starter_code = _extract_python_code(prob_data)

        if not statement:
            soup = BeautifulSoup(prob_resp.text, "html.parser")
            main_block = soup.find("main") or soup.body
            statement = html_to_text(str(main_block))[:4000] if main_block else ""

        return {
            "platform": "gfg",
            "title": title,
            "slug": slug,
            "difficulty": difficulty,
            "url": url,
            "statement": statement,
            "starter_code": starter_code,
            "language": "Python3",
        }


async def submit_solution(slug: str, code: str, cookie: str = "", dry_run: bool = True) -> dict:
    if dry_run:
        return {"platform": "gfg", "slug": slug, "status": "dry_run", "submitted": False, "code": code}
    if not cookie:
        return {"platform": "gfg", "slug": slug, "status": "missing_credentials", "submitted": False, "code": code}
    return {
        "platform": "gfg",
        "slug": slug,
        "status": "not_implemented",
        "submitted": False,
        "reason": "GFG has no public submission API; wire verified session endpoint when ready.",
        "code": code,
    }
