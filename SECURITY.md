# Security Policy

## Supported Versions

Only the latest commit on the `main` branch and the latest published Docker image / Android APK receive security updates.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately using **GitHub Security Advisories**:
1. Open the repository's **Security** tab on [PUSHPAK-JAISWAL/PTOD-Agent](https://github.com/PUSHPAK-JAISWAL/PTOD-Agent/security/advisories).
2. Click **Report a vulnerability** and include:
   - Affected component (FastAPI backend, Cloudflare Worker, scripts, or Android app)
   - Steps to reproduce or proof of concept
   - Potential impact and any suggested fix

We aim to acknowledge reports within 72 hours.

## Handling Credentials Safely

- Never commit `.env`, `.capture/`, Groq API keys, `AGENT_SECRET`, Render API keys, or platform session cookies (`LEETCODE_SESSION`, `GFG_COOKIE`, `TUF_COOKIE`).
- If a credential is accidentally exposed in a commit, issue, or chat log, **revoke and rotate it immediately** (log out and back in for platform cookies; regenerate API keys in the provider dashboard).
- `POST /run` and `GET /tokens/status` require `X-Agent-Secret` and fail closed when `AGENT_SECRET` is unset.
