import argparse
import getpass
import os
import re
from pathlib import Path

import httpx
from dotenv import dotenv_values

TOKEN_KEYS = (
    "LEETCODE_SESSION",
    "LEETCODE_CSRFTOKEN",
    "GFG_COOKIE",
    "TUF_COOKIE",
    "TUF_TOKEN",
)
LEETCODE_GRAPHQL_URL = "https://leetcode.com/graphql/"
RENDER_API_BASE = "https://api.render.com/v1"
ENV_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _format_env_value(value: str) -> str:
    clean = value.replace("\r", "").replace("\n", "")
    if any(ch in clean for ch in (" ", "\t", "#", '"', "'")):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def update_env_file(path: Path, updates: dict[str, str], *, allow_empty: bool = False) -> list[str]:
    pending = {k: v for k, v in updates.items() if allow_empty or v != ""}
    if not pending:
        return []

    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    updated: set[str] = set()
    output: list[str] = []

    for line in lines:
        match = ENV_LINE_RE.match(line)
        if match and match.group(1) in pending:
            key = match.group(1)
            output.append(f"{key}={_format_env_value(pending[key])}")
            updated.add(key)
        else:
            output.append(line)

    for key, value in pending.items():
        if key not in updated:
            output.append(f"{key}={_format_env_value(value)}")
            updated.add(key)

    path.write_text("\n".join(output) + "\n", encoding="utf-8")
    return [k for k in pending if k in updated]


def verify_leetcode_session(session: str, csrftoken: str, timeout: float = 15.0) -> tuple[bool, str]:
    if not session or not csrftoken:
        return False, "Missing LEETCODE_SESSION or LEETCODE_CSRFTOKEN"

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Content-Type": "application/json",
        "Origin": "https://leetcode.com",
        "Referer": "https://leetcode.com/",
        "x-csrftoken": csrftoken,
        "Cookie": f"LEETCODE_SESSION={session}; csrftoken={csrftoken}",
    }
    payload = {"query": "{ userStatus { isSignedIn username } }"}

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.post(LEETCODE_GRAPHQL_URL, headers=headers, json=payload)
        if resp.status_code != 200:
            return False, f"HTTP {resp.status_code}"
        user = ((resp.json().get("data") or {}).get("userStatus")) or {}
        if user.get("isSignedIn"):
            return True, str(user.get("username") or "signed-in")
        return False, "Session invalid or expired"
    except (httpx.HTTPError, ValueError) as exc:
        return False, f"Verification failed: {exc.__class__.__name__}"


def sync_render_env_vars(
    service_id: str,
    api_key: str,
    env_vars: dict[str, str],
    trigger_deploy: bool = False,
    timeout: float = 20.0,
) -> list[dict]:
    if not service_id or not api_key:
        raise ValueError("RENDER_SERVICE_ID and RENDER_API_KEY are required for Render sync")

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    results: list[dict] = []

    with httpx.Client(timeout=timeout) as client:
        for key, value in env_vars.items():
            if not value:
                continue
            url = f"{RENDER_API_BASE}/services/{service_id}/env-vars/{key}"
            resp = client.put(url, headers=headers, json={"value": value})
            results.append({"key": key, "status_code": resp.status_code, "ok": 200 <= resp.status_code < 300})

        if trigger_deploy:
            deploy_url = f"{RENDER_API_BASE}/services/{service_id}/deploys"
            resp = client.post(deploy_url, headers=headers)
            results.append({"action": "deploy", "status_code": resp.status_code, "ok": 200 <= resp.status_code < 300})

    return results


def _print_instructions() -> None:
    print("Copy tokens manually from browser DevTools (values are hidden and never printed):")
    print("- LeetCode: Application -> Cookies -> https://leetcode.com -> LEETCODE_SESSION, csrftoken")
    print("- GFG:      Network (Fetch/XHR) -> Request Headers -> Cookie")
    print("- TUF:      Network (Fetch/XHR) -> Request Headers -> Cookie / Authorization token")
    print("Press Enter on any prompt to keep the existing .env value.\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update POTD session tokens in .env and optionally sync to Render.")
    parser.add_argument("--env-file", default=".env", help="Path to local .env file (default: .env)")
    parser.add_argument("--from-env", action="store_true", help="Skip prompts and use existing non-empty .env tokens")
    parser.add_argument("--sync-render", action="store_true", help="Sync non-empty token keys to Render per-key API")
    parser.add_argument("--deploy", action="store_true", help="Trigger a Render deploy after syncing")
    parser.add_argument("--skip-verify", action="store_true", help="Skip LeetCode session verification")
    args = parser.parse_args(argv)

    env_path = Path(args.env_file)
    existing = {k: str(v or "") for k, v in dotenv_values(env_path).items()} if env_path.exists() else {}

    updates: dict[str, str] = {}
    if not args.from_env:
        _print_instructions()
        for key in TOKEN_KEYS:
            state = "set" if existing.get(key) else "empty"
            entered = getpass.getpass(f"{key} ({state}, Enter to keep): ").strip()
            if entered:
                updates[key] = entered

        if updates:
            changed = update_env_file(env_path, updates)
            print(f"Updated {env_path}: {', '.join(changed)}")
        else:
            print("No .env keys changed.")

    effective = {k: updates.get(k) or existing.get(k, "") for k in TOKEN_KEYS}

    if not args.skip_verify and effective["LEETCODE_SESSION"] and effective["LEETCODE_CSRFTOKEN"]:
        ok, detail = verify_leetcode_session(effective["LEETCODE_SESSION"], effective["LEETCODE_CSRFTOKEN"])
        if ok:
            print(f"LeetCode session valid (user: {detail})")
        else:
            print(f"LeetCode session check failed: {detail}")

    if args.sync_render:
        render_api_key = os.getenv("RENDER_API_KEY") or existing.get("RENDER_API_KEY", "")
        render_service_id = os.getenv("RENDER_SERVICE_ID") or existing.get("RENDER_SERVICE_ID", "")
        if not render_api_key or not render_service_id:
            print("Missing RENDER_API_KEY or RENDER_SERVICE_ID; skipping Render sync.")
            return 1

        to_sync = {k: v for k, v in effective.items() if v}
        if not to_sync:
            print("No non-empty token keys to sync to Render.")
            return 0

        results = sync_render_env_vars(render_service_id, render_api_key, to_sync, trigger_deploy=args.deploy)
        for item in results:
            label = item.get("key") or item.get("action")
            print(f"Render {label}: HTTP {item['status_code']} ({'ok' if item['ok'] else 'failed'})")
        if any(not item["ok"] for item in results):
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
