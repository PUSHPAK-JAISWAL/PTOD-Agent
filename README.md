# PTOD-Agent

Experimental FastAPI + LangChain agent (`openai/gpt-oss-120b` via Groq) for fetching and processing daily POTD questions from **LeetCode**, **GeeksforGeeks**, and **takeUforward**, triggered daily at a random time between **12:00 AM IST and 12:00 PM IST** by a **Cloudflare Worker**.

## Structure

- `src/ptod_agent/` — FastAPI server, parallel per-platform async workers, and platform clients/tools.
- `worker/` — Cloudflare Worker cron scheduler (uses KV to pick one random IST timestamp daily, wakes Render `/health`, then triggers `POST /run`).
- `Dockerfile` — Multi-stage `python:3.12-slim` image built with `uv` and compiled bytecode for fast container boot.
- `.github/workflows/docker-publish.yml` — Builds and pushes the image to Docker Hub.

## Architecture & Groq Rate-Limit Tuning

`POST /run` uses a **parallel per-platform async worker pipeline** designed around **Groq `openai/gpt-oss-120b` Free Tier limits** (`10 RPM`, `100 RPD`, `8,000 TPM`, `200,000 TPD`):

1. **Parallel HTTP fetch (`asyncio.gather`)** — Fetches today's POTD from requested platforms concurrently (`0` LLM tokens).
2. **Compact isolated prompts** — Trims each statement to `PROMPT_MAX_STATEMENT_CHARS` (default `1800`) and sends one focused, single-turn prompt per platform (`3` total LLM requests instead of a multi-turn tool loop, zero cross-platform context bloat).
3. **Bounded LLM concurrency (`asyncio.Semaphore`)** — Limits concurrent Groq calls to `LLM_MAX_CONCURRENCY` (default `2`) to stay safely under `8K TPM`, with `429` retry/backoff handling (honoring `retry-after` when returned).
4. **Model tuning for `openai/gpt-oss-120b`**:
   - `LLM_EFFORT_LADDER=low,medium,high` (supported: `low`, `medium`, `high`; default start `LLM_REASONING_EFFORT=low`) to minimize latency and reasoning token burn on easy problems while escalating only when needed.
   - `include_reasoning=false` via `model_kwargs` (`reasoning_format` is **not** supported on `gpt-oss-120b` and returns `400`).
   - `LLM_MAX_COMPLETION_TOKENS=2000` (preferred over deprecated `max_tokens`) so `medium`/`high` reasoning + code fits cleanly.
5. **Multi-step LangChain tool pipeline** — Each platform runs `get_*_potd` -> `validate_python_code` (AST syntax check) -> `run_python_smoke_test` (isolated subprocess with `LOCAL_TEST_TIMEOUT_SECONDS=2.0` and empty env) -> `submit_*_potd` (`DRY_RUN=true` by default). On syntax, smoke-test, or judge failures (e.g., Time Limit Exceeded / Wrong Answer), the worker escalates `reasoning_effort` (`low` -> `medium` -> `high`) with compact verdict/code feedback. Non-retryable statuses (`auth_expired`, `blocked_by_challenge`, `missing_credentials`, etc.) stop immediately with zero wasted tokens.

If you upgrade to Groq's Developer Tier (`1K RPM`, `250K TPM`), you can raise `LLM_MAX_CONCURRENCY=3`.

## Local Setup

1. Install dependencies (Python 3.12 via `uv`):
   ```powershell
   uv sync
   ```
2. Copy `.env.example` to `.env` and fill in `GROQ_API_KEY` and `AGENT_SECRET`.
3. Run the FastAPI server:
   - **Local dev (auto-reload, `127.0.0.1:8000`)**:
     ```powershell
     uv run fastapi dev src/ptod_agent/main.py
     ```
   - **Production CLI (`0.0.0.0:10000`, no reload)**:
     ```powershell
     uv run fastapi run src/ptod_agent/main.py --port 10000
     ```
   - **Docker (`Dockerfile`)**: Uses `uvicorn ptod_agent.main:app --host 0.0.0.0 --port ${PORT:-10000} --no-access-log` directly for slightly faster cold-start than the `fastapi` CLI wrapper.
4. Test endpoints:
   - `GET /health`
   - `GET /potd/leetcode`, `GET /potd/gfg`, `GET /potd/tuf`
   - `POST /run` with header `X-Agent-Secret: <AGENT_SECRET>` (`DRY_RUN=true` by default)

## Security Note

- **Never commit `.env`** — both `.gitignore` and `.dockerignore` exclude `.env` and `.env.*` (keeping only `.env.example`).
- If an API key is ever pasted into chat, logs, or commits, **revoke and rotate it immediately** in the Groq Console and update your Render environment variables.

## Live Submissions, Session Tokens & Expiry

- **Why `POST /run` does not submit by default:** `DRY_RUN=true` is enabled as a safe default until you configure your session cookies and opt into live submissions (`DRY_RUN=false`). All three platforms (**LeetCode**, **GeeksforGeeks**, and **takeUforward**) now have submit and poll clients implemented.
- **Enable live LeetCode submission:** copy your own `LEETCODE_SESSION` and `csrftoken` values from browser DevTools (`Application -> Cookies -> https://leetcode.com`) into local `.env` (never commit) and Render environment variables, then set `DRY_RUN=false`.
- **When tokens expire or change:** the service stays **healthy** (`GET /health` still returns `200 OK`); only that platform returns `auth_expired` with an `action_required` message while the other platforms keep running.
- **Automatic alerts:** set `NOTIFY_WEBHOOK_URL` (Discord or any compatible JSON webhook) to receive daily run summaries and immediate `auth_expired` / failure alerts.
- **Refresh expired tokens:** run the interactive helper script (uses hidden prompts, validates your LeetCode session, and preserves unrelated `.env` keys):
  ```powershell
  uv run python scripts/update_tokens.py
  ```
- **Sync updated tokens to Render:** add `RENDER_API_KEY` and `RENDER_SERVICE_ID` to `.env`, then run:
  ```powershell
  uv run python scripts/update_tokens.py --sync-render
  ```
  This uses Render's safe per-key endpoint (`PUT /v1/services/{id}/env-vars/{key}`) so unrelated environment variables are never wiped. Add `--deploy` to trigger an immediate redeploy, or `--from-env` to push existing `.env` token values without prompting.
- **Webhook alerts:** when `NOTIFY_WEBHOOK_URL` is configured, failure/expiry alerts include the exact `uv run python scripts/update_tokens.py --sync-render` refresh command.
- **Capture the real GFG submit request (DevTools):** open **Network -> Fetch/XHR**, click **Submit** on a problem, find the `POST` request whose **Response** is `{"results": {"submission_id": "..."}}` (ignore Meta/Facebook Pixel `CompleteRegistration` events), and inspect its **Request URL**, **Payload**, and auth headers/cookies.

### Interactive Browser Token & API Capture

Alternatively, use the optional Playwright helper script. It opens a **visible** Chromium window (`headless=False` by default) so you can sign in and submit manually past any Google Sign-In, OTP, Turnstile, or reCAPTCHA challenge (no bypass).

One-time optional install (kept out of the production Docker image):

```powershell
uv sync --group capture
uv run playwright install chromium
```

Run the capture helper attached to your **already-open normal Chrome** (fast, already logged in, avoids fresh-automation warnings; requires `chrome://inspect/#remote-debugging` ON):

```powershell
uv run python scripts/capture_session.py --attach
```

Or launch a separate Chrome window (one platform at a time, skipping non-JSON response bodies):

```powershell
uv run python scripts/capture_session.py
```

Optional flags: `--platforms gfg,tuf`, `--attach`, `--cdp-url http://127.0.0.1:9222`, `--channel chromium`, `--all-tabs`, `--sync-render`, `--deploy`, `--user-data-dir .capture/browser_profile`.

#### Fast Zero-Browser Capture (Recommended — 5 Seconds)

If launching a browser via Playwright feels slow, use your normal fast Chrome instead:
1. Open DevTools (`F12`) → **Network → Fetch/XHR**.
2. Click **Submit** on LeetCode, GFG, or TUF.
3. Right-click that `POST` request → **Copy → Copy as cURL (bash)**.
4. Run:
   ```powershell
   uv run python scripts/import_curl.py --clipboard
   ```
   Add `--sync-render` (and `--deploy`) to update Render directly.

- **Tokens:** saved directly to gitignored `.env` (values are never printed).
- **API schema:** a redacted summary containing only header names and JSON key shapes (zero values) is saved to gitignored `.capture/summary.json`. Share `.capture/summary.json` to wire GFG and TUF submit endpoints cleanly.

## Tests & Lint

```powershell
uv run ruff check src tests
uv run pytest
node --check worker/src/index.js
```

## GitHub Actions & Docker Hub

Add these repository secrets in GitHub:
- `DOCKERHUB_USERNAME`
- `DOCKERHUB_TOKEN`

Pushes to `main` publish `<DOCKERHUB_USERNAME>/ptod-agent:latest` and `<DOCKERHUB_USERNAME>/ptod-agent:<sha>`.

## Render Deployment

Create a Web Service from your Docker Hub image and configure environment variables from `.env.example`.

- Health check path: `/health`
- Keep `DRY_RUN=true` until you verify outputs and add your own session credentials.
- Note: LeetCode and GeeksforGeeks enforce anti-bot/CAPTCHA checks on login; do not automate login.

## Cloudflare Worker Setup

```powershell
cd worker
npx wrangler kv namespace create POTD_KV
```

Update `id` and `RENDER_URL` in `worker/wrangler.toml`, then set the secret and deploy:

```powershell
npx wrangler secret put AGENT_SECRET
npx wrangler deploy
```

Manual checks:
- `GET https://ptod-agent-scheduler.pushpakmjaiswal.workers.dev/status`
- `POST https://ptod-agent-scheduler.pushpakmjaiswal.workers.dev/trigger` with header `X-Agent-Secret: <AGENT_SECRET>`
- Live logs (Observability is enabled in `worker/wrangler.toml`): `cd worker && npx wrangler tail`

## Quick Token Refresh Cheat Sheet (For Later)

Tokens do **not** change on every submission — only refresh a platform when it expires or if you log out:

| Platform | Env Variable(s) | Typical Lifetime | Fastest Refresh |
| :--- | :--- | :--- | :--- |
| **LeetCode** | `LEETCODE_SESSION`, `LEETCODE_CSRFTOKEN` | Weeks–months | DevTools → Application → Cookies → `uv run python scripts/update_tokens.py --sync-render --deploy` |
| **GeeksforGeeks** | `GFG_COOKIE` (needs `oauthToken` + `gfguserName` + `csrftoken`) | ~90 days | Click Submit → DevTools Network → Copy `submit/compile/` as cURL → `uv run python scripts/import_curl.py --clipboard --sync-render --deploy` |
| **takeUforward** | `TUF_COOKIE` (`session_token=...`; `TUF_TOKEN` is **not** needed) | 30 days (**Google Login**; avoid 1-day OTP) | Click Submit → DevTools Network → Copy `judge/submit` as cURL (`bash` or `cmd`) → `uv run python scripts/import_curl.py --clipboard` |

**Two ways to update Render env vars:**
1. **Automatic (`--sync-render --deploy`)**: Set `RENDER_API_KEY` (from Render Dashboard → Account Settings → API Keys) and `RENDER_SERVICE_ID` (from the Render service URL, e.g. `srv-...`) in your local `.env`, then run:
   ```powershell
   uv run python scripts/update_tokens.py --from-env --sync-render --deploy
   ```
   *(Uses Render's safe per-key endpoint `PUT /v1/services/{id}/env-vars/{key}`, so unrelated vars like `GROQ_API_KEY` and `AGENT_SECRET` are never wiped.)*
2. **Manual (without Render API key)**: Run `uv run python scripts/import_curl.py --clipboard` (saves clean cookies to local `.env`), then copy the updated value from `.env` into **Render → Environment** and save. For TUF, only `session_token=...` is needed in `TUF_COOKIE`.

## Android Monitor App (`mobile/`)

- Built automatically via [.github/workflows/android-build.yml](.github/workflows/android-build.yml) and published to **GitHub Releases** as `PTODAgent-android.apk`.
- Pre-configured with Render (`https://ptod-agent.onrender.com`) and Worker (`https://ptod-agent-scheduler.pushpakmjaiswal.workers.dev`).
- Alerts separately on **Token Expired** (red) and **Code Submission Failed** (amber, with test cases & reasoning effort), includes one-tap **Copy Refresh Command**, and supports **in-app APK self-updates** from GitHub Releases.
