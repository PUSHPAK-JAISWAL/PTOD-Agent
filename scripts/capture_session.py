import argparse
import json
import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from dotenv import dotenv_values

try:
    from scripts.update_tokens import (
        sync_render_env_vars,
        update_env_file,
        verify_leetcode_session,
    )
except ImportError:
    from update_tokens import (  # type: ignore[no-redef]
        sync_render_env_vars,
        update_env_file,
        verify_leetcode_session,
    )

TRACKING_COOKIE_PREFIXES = ("_ga", "_gid", "_gat", "_cl", "_fb", "g_state", "_gcl", "ajs_")
ALLOWED_HOSTS = ("leetcode.com", "geeksforgeeks.org", "takeuforward.org")
IGNORED_HOST_SUBSTRINGS = (
    "facebook.com",
    "google-analytics",
    "clarity.ms",
    "doubleclick",
    "recaptcha",
    "turnstile",
    "googletagmanager",
    "pixel",
)
IGNORED_PATH_MARKERS = ("recaptcha", "turnstile", "/pixel", "fbevents")
GET_PATH_KEYWORDS = ("submit", "submission", "check", "result", "auth/me", "metainfo")
AUTH_HEADER_NAMES = ("authorization", "cookie", "x-csrftoken", "x-csrf-token", "x-extra-info")
SECRET_QUERY_KEYS = ("token", "key", "sig", "signature", "session", "auth", "code", "csrftoken")

PLATFORM_URLS = {
    "leetcode": "https://leetcode.com/problemset/",
    "gfg": "https://www.geeksforgeeks.org/problem-of-the-day",
    "tuf": "https://takeuforward.org/potd",
}


def filter_cookie_header(cookies: list[dict], domain_suffix: str) -> str:
    suffix = domain_suffix.lower().lstrip(".")
    if not suffix:
        return ""
    selected: dict[str, str] = {}
    for cookie in cookies:
        domain = str(cookie.get("domain") or "").lower().lstrip(".")
        if domain != suffix and not domain.endswith(f".{suffix}"):
            continue
        name = str(cookie.get("name") or "").strip()
        value = str(cookie.get("value") or "")
        if not name or not value:
            continue
        if name.lower().startswith(TRACKING_COOKIE_PREFIXES):
            continue
        selected[name] = value
    return "; ".join(f"{name}={value}" for name, value in selected.items())


def extract_json_keys(obj: object, depth: int = 0, max_depth: int = 2) -> object:
    if obj is None:
        return "null"
    if isinstance(obj, bool):
        return "bool"
    if isinstance(obj, int):
        return "int"
    if isinstance(obj, float):
        return "float"
    if isinstance(obj, str):
        return "str"
    if isinstance(obj, dict):
        if depth >= max_depth:
            return "dict"
        return {str(k): extract_json_keys(v, depth + 1, max_depth) for k, v in obj.items()}
    if isinstance(obj, list):
        if not obj:
            return []
        if depth >= max_depth:
            return ["<item>"]
        return [extract_json_keys(obj[0], depth + 1, max_depth)]
    return type(obj).__name__


def _parse_body_schema(body: str | None) -> object:
    if not body or not body.strip():
        return None
    try:
        parsed = json.loads(body)
    except (TypeError, json.JSONDecodeError):
        return "<non-json>"
    return extract_json_keys(parsed)


def _redact_url_query(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.query:
        return url
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    redacted = [(k, "<redacted>" if k.lower() in SECRET_QUERY_KEYS else v) for k, v in pairs]
    return urlunparse(parsed._replace(query=urlencode(redacted)))


def sanitize_exchange(
    method: str,
    url: str,
    status: int | None,
    req_headers: dict[str, str],
    req_body: str | None,
    resp_body: str | None,
) -> dict:
    header_names = sorted({str(k).lower() for k in (req_headers or {})})
    auth_present = [name for name in AUTH_HEADER_NAMES if name in header_names]
    return {
        "method": method.upper(),
        "url": _redact_url_query(url),
        "status": status,
        "request_header_names": header_names,
        "auth_headers_present": auth_present,
        "request_body_keys": _parse_body_schema(req_body),
        "response_body_keys": _parse_body_schema(resp_body),
    }


def should_capture_request(method: str, url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if any(bad in host for bad in IGNORED_HOST_SUBSTRINGS):
        return False
    path_low = parsed.path.lower()
    if any(marker in path_low for marker in IGNORED_PATH_MARKERS):
        return False
    if not any(host == allowed or host.endswith(f".{allowed}") for allowed in ALLOWED_HOSTS):
        return False

    verb = method.upper()
    if verb in ("POST", "PUT", "PATCH"):
        return True
    if verb == "GET":
        return any(kw in path_low for kw in GET_PATH_KEYWORDS)
    return False


def _extract_named_cookie(cookies: list[dict], domain_suffix: str, target_name: str) -> str:
    suffix = domain_suffix.lower().lstrip(".")
    for cookie in cookies:
        domain = str(cookie.get("domain") or "").lower().lstrip(".")
        if domain != suffix and not domain.endswith(f".{suffix}"):
            continue
        if str(cookie.get("name") or "") == target_name:
            return str(cookie.get("value") or "")
    return ""


def capture_sessions(
    platforms: list[str],
    env_path: Path,
    summary_path: Path,
    headless: bool = False,
    user_data_dir: str | None = None,
    sync_render: bool = False,
    deploy: bool = False,
    skip_verify: bool = False,
) -> dict:
    from playwright.sync_api import sync_playwright

    requested = [p for p in dict.fromkeys(platforms) if p in PLATFORM_URLS]
    if not requested:
        raise ValueError(f"No valid platforms requested. Choose from: {', '.join(PLATFORM_URLS)}")

    if headless:
        print("Warning: --headless enabled. Interactive login, OTP, or CAPTCHA checks normally require a visible window.")

    exchanges: list[dict] = []
    captured_tuf_token = ""

    def _on_response(response) -> None:
        nonlocal captured_tuf_token
        req = response.request
        url = req.url
        headers = req.headers or {}
        host = (urlparse(url).hostname or "").lower()

        if host == "backend-go.takeuforward.org":
            auth = headers.get("authorization") or headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                token = auth.split(None, 1)[1].strip()
                if token:
                    captured_tuf_token = token

        if not should_capture_request(req.method, url):
            return

        try:
            resp_body = response.text()
        except Exception:  # noqa: BLE001
            resp_body = None

        exchanges.append(
            sanitize_exchange(
                method=req.method,
                url=url,
                status=response.status,
                req_headers=headers,
                req_body=req.post_data,
                resp_body=resp_body,
            )
        )

    with sync_playwright() as p:
        browser = None
        if user_data_dir:
            profile_path = Path(user_data_dir)
            profile_path.mkdir(parents=True, exist_ok=True)
            context = p.chromium.launch_persistent_context(str(profile_path), headless=headless)
        else:
            browser = p.chromium.launch(headless=headless)
            context = browser.new_context()

        context.on("response", _on_response)

        pages = []
        for idx, name in enumerate(requested):
            page = context.pages[0] if idx == 0 and context.pages else context.new_page()
            page.goto(PLATFORM_URLS[name], wait_until="domcontentloaded")
            pages.append(page)

        print(f"\nOpened tabs for: {', '.join(requested)}")
        print("Sign in manually and submit once on each platform you want to capture.")
        input("Press Enter here when finished to save tokens and redacted API schemas... ")

        cookies = context.cookies()
        context.close()
        if browser is not None:
            browser.close()

    updates: dict[str, str] = {}
    if "leetcode" in requested:
        lc_session = _extract_named_cookie(cookies, "leetcode.com", "LEETCODE_SESSION")
        lc_csrf = _extract_named_cookie(cookies, "leetcode.com", "csrftoken")
        if lc_session:
            updates["LEETCODE_SESSION"] = lc_session
        if lc_csrf:
            updates["LEETCODE_CSRFTOKEN"] = lc_csrf
        print(f"LEETCODE_SESSION: {'(set)' if lc_session else '(not found)'}")
        print(f"LEETCODE_CSRFTOKEN: {'(set)' if lc_csrf else '(not found)'}")

    if "gfg" in requested:
        gfg_cookie = filter_cookie_header(cookies, "geeksforgeeks.org")
        if gfg_cookie:
            updates["GFG_COOKIE"] = gfg_cookie
        print(f"GFG_COOKIE: {'(set)' if gfg_cookie else '(not found)'}")

    if "tuf" in requested:
        tuf_cookie = filter_cookie_header(cookies, "takeuforward.org")
        if tuf_cookie:
            updates["TUF_COOKIE"] = tuf_cookie
        if captured_tuf_token:
            updates["TUF_TOKEN"] = captured_tuf_token
        print(f"TUF_COOKIE: {'(set)' if tuf_cookie else '(not found)'}")
        print(f"TUF_TOKEN: {'(set)' if captured_tuf_token else '(not found)'}")

    if updates:
        changed = update_env_file(env_path, updates)
        print(f"Updated {env_path}: {', '.join(changed)}")
    else:
        print("No token keys captured; .env unchanged.")

    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps({"exchanges": exchanges}, indent=2) + "\n", encoding="utf-8")
    print(f"Captured {len(exchanges)} sanitized exchange(s) -> {summary_path}")

    existing = {k: str(v or "") for k, v in dotenv_values(env_path).items()} if env_path.exists() else {}
    effective = {**existing, **updates}

    if not skip_verify and effective.get("LEETCODE_SESSION") and effective.get("LEETCODE_CSRFTOKEN"):
        ok, detail = verify_leetcode_session(effective["LEETCODE_SESSION"], effective["LEETCODE_CSRFTOKEN"])
        if ok:
            print(f"LeetCode session valid (user: {detail})")
        else:
            print(f"LeetCode session check failed: {detail}")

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

    return {"updated_keys": list(updates.keys()), "exchange_count": len(exchanges), "summary_path": str(summary_path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Open a browser to capture session cookies and redacted API schemas."
    )
    parser.add_argument("--platforms", default="leetcode,gfg,tuf", help="Comma-separated platforms (default: leetcode,gfg,tuf)")
    parser.add_argument("--env-file", default=".env", help="Path to local .env file (default: .env)")
    parser.add_argument("--summary-file", default=".capture/summary.json", help="Path to redacted schema output")
    parser.add_argument("--headless", action="store_true", help="Run Chromium headless (not recommended for login)")
    parser.add_argument("--user-data-dir", default=None, help="Optional persistent browser profile dir")
    parser.add_argument("--sync-render", action="store_true", help="Sync captured keys to Render per-key API")
    parser.add_argument("--deploy", action="store_true", help="Trigger Render deploy after syncing")
    parser.add_argument("--skip-verify", action="store_true", help="Skip LeetCode session check")
    args = parser.parse_args(argv)

    platforms = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
    capture_sessions(
        platforms=platforms,
        env_path=Path(args.env_file),
        summary_path=Path(args.summary_file),
        headless=args.headless,
        user_data_dir=args.user_data_dir,
        sync_render=args.sync_render,
        deploy=args.deploy,
        skip_verify=args.skip_verify,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
