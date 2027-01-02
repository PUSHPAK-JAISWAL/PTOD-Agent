import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values

try:
    from scripts.capture_session import (
        TRACKING_COOKIE_PREFIXES,
        filter_cookie_header,
        sanitize_exchange,
    )
    from scripts.update_tokens import (
        sync_render_env_vars,
        update_env_file,
        verify_leetcode_session,
    )
except ImportError:
    from capture_session import (  # type: ignore[no-redef]
        TRACKING_COOKIE_PREFIXES,
        filter_cookie_header,
        sanitize_exchange,
    )
    from update_tokens import (  # type: ignore[no-redef]
        sync_render_env_vars,
        update_env_file,
        verify_leetcode_session,
    )


def _normalize_curl(raw: str) -> str:
    text = raw.strip()
    is_cmd = '^"' in text or "^\r\n" in text or "^\n" in text
    if is_cmd:
        text = re.sub(r"\^\r?\n\s*", " ", text)
        text = text.replace("^\\^\"", '\\"')
        text = text.replace("^\\^\\", "\\\\")
        text = text.replace('^"', '"')
        text = text.replace("^%", "%").replace("^$", "$")
        text = re.sub(r"\^([(){}\[\]<>&|^])", r"\1", text)
    else:
        text = re.sub(r"`\r?\n\s*", " ", text)
        text = re.sub(r"\\\r?\n\s*", " ", text)
    return text


def _parse_cookie_string(cookie_header: str, domain: str) -> list[dict]:
    cookies = []
    for part in cookie_header.split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or not value:
            continue
        if name.lower().startswith(TRACKING_COOKIE_PREFIXES):
            continue
        cookies.append({"name": name, "value": value, "domain": domain})
    return cookies


def parse_curl_command(raw: str) -> dict:
    normalized = _normalize_curl(raw)
    if not normalized:
        raise ValueError("Empty cURL input")

    try:
        tokens = shlex.split(normalized, posix=True)
    except ValueError:
        url_match = re.search(r'(?:--url\s+)?["\']?(https?://[^\s"\']+)', normalized)
        cookie_match = re.search(r'(?:-b|--cookie|-H\s+["\']cookie:\s*)\s*["\']([^"\']+)["\']', normalized, re.IGNORECASE)
        if not url_match:
            raise ValueError("Could not parse cURL command (copy via DevTools -> Copy as cURL bash/cmd).") from None
        headers_fb = {"cookie": cookie_match.group(1).strip()} if cookie_match else {}
        return {"method": "POST" if "--data" in normalized else "GET", "url": url_match.group(1), "headers": headers_fb, "body": None}
    if tokens and tokens[0].lower().endswith("curl"):
        tokens = tokens[1:]

    method = ""
    url = ""
    headers: dict[str, str] = {}
    body: str | None = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-X", "--request") and i + 1 < len(tokens):
            method = tokens[i + 1].upper()
            i += 2
        elif tok in ("-H", "--header") and i + 1 < len(tokens):
            header = tokens[i + 1]
            if ":" in header:
                key, val = header.split(":", 1)
                headers[key.strip().lower()] = val.strip()
            i += 2
        elif tok in ("-b", "--cookie") and i + 1 < len(tokens):
            headers["cookie"] = tokens[i + 1].strip()
            i += 2
        elif tok in ("-d", "--data", "--data-raw", "--data-binary", "--data-urlencode") and i + 1 < len(tokens):
            body = tokens[i + 1]
            i += 2
        elif tok == "--url" and i + 1 < len(tokens):
            url = tokens[i + 1]
            i += 2
        elif tok.startswith(("http://", "https://")) and not url:
            url = tok
            i += 1
        else:
            i += 1

    if not url:
        url_match = re.search(r"https?://[^\s\"']+", normalized)
        if url_match:
            url = url_match.group(0)
    if not url:
        preview = " ".join(normalized.split())[:60]
        raise ValueError(f"No URL found in cURL command (starts with: {preview!r})")
    if not method:
        method = "POST" if body is not None else "GET"

    return {"method": method, "url": url, "headers": headers, "body": body}


def extract_tokens_from_curl(parsed: dict) -> dict[str, str]:
    host = (urlparse(parsed["url"]).hostname or "").lower()
    headers = parsed["headers"]
    cookie_header = headers.get("cookie", "")
    updates: dict[str, str] = {}

    if host == "leetcode.com" or host.endswith(".leetcode.com"):
        cookies = _parse_cookie_string(cookie_header, "leetcode.com")
        for c in cookies:
            if c["name"] == "LEETCODE_SESSION":
                updates["LEETCODE_SESSION"] = c["value"]
            elif c["name"] == "csrftoken":
                updates["LEETCODE_CSRFTOKEN"] = c["value"]
        csrf_hdr = headers.get("x-csrftoken", "")
        if csrf_hdr and "LEETCODE_CSRFTOKEN" not in updates:
            updates["LEETCODE_CSRFTOKEN"] = csrf_hdr

    elif host == "geeksforgeeks.org" or host.endswith(".geeksforgeeks.org"):
        cookies = _parse_cookie_string(cookie_header, "geeksforgeeks.org")
        filtered = filter_cookie_header(cookies, "geeksforgeeks.org")
        if filtered:
            updates["GFG_COOKIE"] = filtered

    elif host == "takeuforward.org" or host.endswith(".takeuforward.org"):
        cookies = _parse_cookie_string(cookie_header, "takeuforward.org")
        session_cookie = next((c["value"] for c in cookies if c["name"] == "session_token"), "")
        if session_cookie:
            updates["TUF_COOKIE"] = f"session_token={session_cookie}"
        else:
            filtered = filter_cookie_header(cookies, "takeuforward.org")
            if filtered:
                updates["TUF_COOKIE"] = filtered

    return updates


def _read_clipboard() -> str:
    if sys.platform == "win32":
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-Clipboard -Raw",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else ""
    return ""


def _append_summary(summary_path: Path, exchange: dict) -> int:
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    data = {"exchanges": []}
    if summary_path.exists():
        try:
            loaded = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("exchanges"), list):
                data = loaded
        except (OSError, json.JSONDecodeError):
            pass
    data["exchanges"].append(exchange)
    summary_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return len(data["exchanges"])


def import_curl(
    raw: str,
    env_path: Path,
    summary_path: Path,
    *,
    sync_render: bool = False,
    deploy: bool = False,
    skip_verify: bool = False,
) -> dict:
    parsed = parse_curl_command(raw)
    updates = extract_tokens_from_curl(parsed)
    exchange = sanitize_exchange(
        method=parsed["method"],
        url=parsed["url"],
        status=None,
        req_headers=parsed["headers"],
        req_body=parsed["body"],
        resp_body=None,
    )
    total = _append_summary(summary_path, exchange)

    print(f"Captured {exchange['method']} {exchange['url']}")
    print(f"Saved redacted schema -> {summary_path} ({total} total)")

    if updates:
        changed = update_env_file(env_path, updates)
        print(f"Updated {env_path}: {', '.join(changed)}")
    else:
        print("No matching session tokens found in cURL headers (schema still saved).")

    existing = {k: str(v or "") for k, v in dotenv_values(env_path).items()} if env_path.exists() else {}
    effective = {**existing, **updates}

    if (
        not skip_verify
        and effective.get("LEETCODE_SESSION")
        and effective.get("LEETCODE_CSRFTOKEN")
        and ("LEETCODE_SESSION" in updates or "LEETCODE_CSRFTOKEN" in updates)
    ):
        ok, detail = verify_leetcode_session(effective["LEETCODE_SESSION"], effective["LEETCODE_CSRFTOKEN"])
        print(f"LeetCode session valid (user: {detail})" if ok else f"LeetCode session check failed: {detail}")

    if sync_render and updates:
        render_api_key = os.getenv("RENDER_API_KEY") or existing.get("RENDER_API_KEY", "")
        render_service_id = os.getenv("RENDER_SERVICE_ID") or existing.get("RENDER_SERVICE_ID", "")
        if not render_api_key or not render_service_id:
            print("Missing RENDER_API_KEY or RENDER_SERVICE_ID; skipping Render sync.")
        else:
            results = sync_render_env_vars(render_service_id, render_api_key, updates, trigger_deploy=deploy)
            for item in results:
                label = item.get("key") or item.get("action")
                print(f"Render {label}: HTTP {item['status_code']} ({'ok' if item['ok'] else 'failed'})")

    return {"updated_keys": list(updates.keys()), "exchange": exchange, "total_exchanges": total}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fast zero-browser capture: import a DevTools 'Copy as cURL' command into .env and .capture/summary.json."
    )
    parser.add_argument("--env-file", default=".env", help="Path to local .env file (default: .env)")
    parser.add_argument("--summary-file", default=".capture/summary.json", help="Path to redacted schema output")
    parser.add_argument("--clipboard", action="store_true", help="Read cURL command directly from clipboard")
    parser.add_argument("--sync-render", action="store_true", help="Sync extracted tokens to Render per-key API")
    parser.add_argument("--deploy", action="store_true", help="Trigger Render deploy after syncing")
    parser.add_argument("--skip-verify", action="store_true", help="Skip LeetCode session check")
    args = parser.parse_args(argv)

    if args.clipboard:
        raw = _read_clipboard()
        if not raw.strip():
            print("Clipboard is empty. Copy a request as cURL in DevTools first.")
            return 1
    else:
        print("In Chrome DevTools -> Network -> Fetch/XHR -> Right-click POST submit -> Copy -> Copy as cURL (bash).")
        print("Paste below, then press Enter + Ctrl+Z + Enter (Windows) or Ctrl+D (Linux/macOS):")
        raw = sys.stdin.read()

    import_curl(
        raw,
        Path(args.env_file),
        Path(args.summary_file),
        sync_render=args.sync_render,
        deploy=args.deploy,
        skip_verify=args.skip_verify,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
