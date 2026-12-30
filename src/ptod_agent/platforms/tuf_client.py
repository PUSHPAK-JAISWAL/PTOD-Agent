import json
import re

import httpx
from bs4 import BeautifulSoup

from ptod_agent.runtime import BROWSER_HEADERS, html_to_text

POTD_URL = "https://takeuforward.org/potd"
PRACTICE_PREFIX = "https://takeuforward.org/practice/dsa/"
DSA_LINK_RE = re.compile(r"/practice/dsa/([a-z0-9-]+)")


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


async def fetch_daily_problem(timeout: float = 30.0) -> dict:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=BROWSER_HEADERS) as client:
        listing = await client.get(POTD_URL)
        listing.raise_for_status()
        slug, url = _find_slug_from_html(listing.text)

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

        if not starter_code and next_data:
            serialized = json.dumps(next_data)
            code_match = _extract_python_starter(serialized)
            if code_match:
                starter_code = code_match

        return {
            "platform": "tuf",
            "title": title,
            "slug": slug,
            "url": url,
            "statement": statement,
            "starter_code": starter_code,
            "language": "Python",
        }


async def submit_solution(
    slug: str,
    code: str,
    cookie: str = "",
    token: str = "",
    dry_run: bool = True,
) -> dict:
    if dry_run:
        return {"platform": "tuf", "slug": slug, "status": "dry_run", "submitted": False, "code": code}
    if not cookie and not token:
        return {
            "platform": "tuf",
            "slug": slug,
            "status": "missing_credentials",
            "action_required": (
                "Set TUF_COOKIE or TUF_TOKEN via: uv run python scripts/update_tokens.py --sync-render "
                "(TUF submit endpoint is not yet wired)"
            ),
            "submitted": False,
            "code": code,
        }
    return {
        "platform": "tuf",
        "slug": slug,
        "status": "not_implemented",
        "action_required": (
            "TUF private submission endpoint is not yet wired; keep DRY_RUN=true or wire a verified endpoint"
        ),
        "submitted": False,
        "reason": "TUF submission endpoint is not publicly documented; wire verified session endpoint when ready.",
        "code": code,
    }
