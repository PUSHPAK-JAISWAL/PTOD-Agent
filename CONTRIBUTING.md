# Contributing to PTOD-Agent

Thank you for your interest in contributing to **PTOD-Agent**! Contributions, bug reports, docs improvements, and ideas are welcome.

## Development Setup

### Python Backend (`uv` + Python 3.12)

```powershell
uv sync
Copy-Item .env.example .env
uv run fastapi dev src/ptod_agent/main.py
```

### Cloudflare Worker

```powershell
cd worker
node --check src/index.js
node --test test/index.test.js
```

### Android Monitor App (`mobile/`)

```powershell
cd mobile
npm ci
npm run typecheck
```

## Checks Before Opening a PR

Run all relevant checks locally:

```powershell
uv run ruff check src scripts tests
uv run pytest -v
node --check worker/src/index.js
node --test worker/test/index.test.js
cd mobile && npm run typecheck
```

## Guidelines

- Keep changes focused, readable, and minimal in comments.
- Never commit `.env`, `.capture/`, API keys, session cookies, or JWTs.
- All automated unit tests in `tests/` and `worker/test/` must remain **offline** (mock external HTTP calls) so GitHub Actions stays reliable.
- Do not add automated login or CAPTCHA/anti-bot bypass code.
- Use clear, descriptive commit messages (e.g., `feat:`, `fix:`, `docs:`, `test:`).

## Reporting Issues & Proposing Features

- Use the [Bug report](.github/ISSUE_TEMPLATE/bug_report.md) or [Feature request](.github/ISSUE_TEMPLATE/feature_request.md) template, or open a **blank issue** for anything else.
- Please redact any personal cookies, tokens, or API keys before pasting logs.
