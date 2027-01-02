export const DEFAULT_RENDER_URL = "https://ptod-agent.onrender.com";
export const DEFAULT_WORKER_URL = "https://ptod-agent-scheduler.pushpakmjaiswal.workers.dev";

export const PLATFORM_META: Record<
  string,
  { label: string; envVars: string; command: string; hint: string }
> = {
  leetcode: {
    label: "LeetCode",
    envVars: "LEETCODE_SESSION, LEETCODE_CSRFTOKEN",
    command: "uv run python scripts/update_tokens.py",
    hint: "Copy LEETCODE_SESSION and csrftoken from DevTools -> Application -> Cookies -> leetcode.com. Add --sync-render --deploy if RENDER_API_KEY is set.",
  },
  gfg: {
    label: "GeeksforGeeks",
    envVars: "GFG_COOKIE",
    command: "uv run python scripts/import_curl.py --clipboard",
    hint: "Click Submit on GFG, copy POST .../submit/compile/ as cURL (bash or cmd). Add --sync-render --deploy if RENDER_API_KEY is set.",
  },
  tuf: {
    label: "takeUforward",
    envVars: "TUF_COOKIE (session_token=...)",
    command: "uv run python scripts/import_curl.py --clipboard",
    hint: "Use Google Login on TUF (avoid 1-day OTP), copy judge/submit as cURL (bash or cmd). Only session_token=... is saved.",
  },
};

export const PLATFORM_ORDER = ["leetcode", "gfg", "tuf"];

export function statusColor(status: string): string {
  const s = status.toLowerCase();
  if (s === "accepted" || s === "correct" || s === "done" || s === "online") return "#22c55e";
  if (s === "dry_run" || s === "pending" || s === "triggered" || s === "manual_triggered") {
    return "#38bdf8";
  }
  if (
    s === "auth_expired" ||
    s === "blocked_by_challenge" ||
    s === "missing_credentials" ||
    s === "failed" ||
    s === "error" ||
    s === "syntax_error" ||
    s === "smoke_test_failed"
  ) {
    return "#ef4444";
  }
  return "#a1a1aa";
}
