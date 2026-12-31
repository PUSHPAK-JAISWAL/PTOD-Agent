import ast
import re
from contextvars import ContextVar

import httpx
from bs4 import BeautifulSoup

dry_run_override: ContextVar[bool | None] = ContextVar("dry_run_override", default=None)

FENCED_CODE_RE = re.compile(r"```([a-zA-Z0-9_+-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)
AUTH_ALERT_STATUSES = {"auth_expired", "blocked_by_challenge", "missing_credentials"}
ALERT_STATUSES = AUTH_ALERT_STATUSES | {"syntax_error", "smoke_test_failed", "error"}
OK_STATUSES = {"accepted", "dry_run", "correct"}
REFRESH_TOKENS_HINT = "Update tokens: uv run python scripts/update_tokens.py --sync-render"
VALID_REASONING_EFFORTS = ("low", "medium", "high")

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def html_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    text = soup.get_text("\n")
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def compact_text(text: str, max_chars: int) -> str:
    if not text or max_chars <= 0:
        return ""
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    cut = collapsed[:max_chars]
    if not collapsed[max_chars].isspace():
        head, sep, _ = cut.rpartition(" ")
        if sep and head:
            return head
    return cut.rstrip()


def extract_python_code(text: str) -> str:
    if not text:
        return ""
    matches = FENCED_CODE_RE.findall(text)
    if not matches:
        return text.strip()
    for lang, block in matches:
        if lang.strip().lower() in ("python", "py", "python3"):
            return block.strip()
    return matches[0][1].strip()


def check_python_syntax(code: str) -> tuple[bool, str]:
    if not code or not code.strip():
        return False, "empty code"
    try:
        ast.parse(code)
    except SyntaxError as exc:
        detail = f"line {exc.lineno}: {exc.msg}" if exc.lineno else str(exc.msg)
        return False, detail
    return True, ""


def parse_effort_ladder(raw: str) -> tuple[str, ...]:
    if not raw:
        return VALID_REASONING_EFFORTS
    seen: list[str] = []
    for part in raw.split(","):
        effort = part.strip().lower()
        if effort in VALID_REASONING_EFFORTS and effort not in seen:
            seen.append(effort)
    return tuple(seen) if seen else VALID_REASONING_EFFORTS


def effective_dry_run(default_value: bool) -> bool:
    override = dry_run_override.get()
    return default_value if override is None else override


async def send_notification(webhook_url: str, results: list[dict], dry_run: bool) -> bool:
    url = (webhook_url or "").strip()
    if not url:
        return False

    has_auth_alert = any(str(item.get("status") or "").lower() in AUTH_ALERT_STATUSES for item in results)
    has_code_fail = any(
        str(item.get("status") or "").lower() not in OK_STATUSES
        and str(item.get("status") or "").lower() not in AUTH_ALERT_STATUSES
        for item in results
    )
    mode = "dry_run" if dry_run else "live"
    if has_auth_alert:
        prefix = "[ALERT] "
    elif has_code_fail:
        prefix = "[CODE FAIL] "
    else:
        prefix = ""
    lines = [f"{prefix}PTOD-Agent run ({mode}): {len(results)} platform(s)"]

    for item in results:
        platform = str(item.get("platform") or "unknown")
        slug = str(item.get("slug") or item.get("title") or "-")
        status = str(item.get("status") or "unknown")
        line = f"- {platform} ({slug}): {status}"
        if status.lower() not in OK_STATUSES:
            submit = item.get("submit") if isinstance(item.get("submit"), dict) else {}
            detail = (
                item.get("action_required")
                or submit.get("action_required")
                or submit.get("error_message")
                or item.get("syntax_error")
                or item.get("error")
                or ""
            )
            if detail:
                line += f" | {compact_text(str(detail), 180)}"
        lines.append(line)

    if has_auth_alert:
        lines.append(REFRESH_TOKENS_HINT)

    content = "\n".join(lines)[:1900]
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json={"content": content})
            return 200 <= resp.status_code < 300
    except Exception:  # noqa: BLE001
        return False
