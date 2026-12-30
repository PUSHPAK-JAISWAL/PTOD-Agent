import ast
import re
from contextvars import ContextVar

from bs4 import BeautifulSoup

dry_run_override: ContextVar[bool | None] = ContextVar("dry_run_override", default=None)

FENCED_CODE_RE = re.compile(r"```([a-zA-Z0-9_+-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)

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


def effective_dry_run(default_value: bool) -> bool:
    override = dry_run_override.get()
    return default_value if override is None else override
