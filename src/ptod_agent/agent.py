import asyncio
import json
import re
import time

from ptod_agent.config import Settings
from ptod_agent.runtime import compact_text, extract_python_code, parse_effort_ladder

SYSTEM_PROMPT = (
    "Solve the coding problem in Python matching the starter signature. "
    "Choose the optimal time and space complexity for the constraints "
    "(avoid O(n^2) when a faster O(n log n) or O(n) approach exists). "
    "Output only valid Python code with minimal comments. No prose."
)

NON_RETRYABLE_STATUSES = {
    "auth_expired",
    "blocked_by_challenge",
    "missing_credentials",
    "missing_problem_id",
    "not_implemented",
    "pending_timeout",
    "unexpected_non_json_response",
}

EFFORT_MIN_COMPLETION_TOKENS = {
    "low": 0,
    "medium": 3584,
    "high": 6144,
}

RETRY_IN_RE = re.compile(r"try again in\s+(?:(\d+)m)?(\d+(?:\.\d+)?)(ms|s)", re.IGNORECASE)


def build_llm(settings: Settings, reasoning_effort: str | None = None):
    from langchain_groq import ChatGroq

    effort = reasoning_effort or settings.llm_reasoning_effort
    max_completion_tokens = max(
        settings.llm_max_completion_tokens,
        EFFORT_MIN_COMPLETION_TOKENS.get(effort, 0),
    )
    return ChatGroq(
        model=settings.groq_model,
        temperature=0,
        api_key=settings.groq_api_key,
        max_retries=settings.llm_max_retries,
        reasoning_effort=effort,
        model_kwargs={
            "include_reasoning": False,
            "max_completion_tokens": max_completion_tokens,
        },
    )


async def run_potd_agent_async(settings: Settings, platforms: list[str]) -> dict:
    from langchain_core.messages import HumanMessage, SystemMessage

    from ptod_agent.tools.code_check import run_python_smoke_test, validate_python_code
    from ptod_agent.tools.gfg import get_gfg_potd, submit_gfg_potd
    from ptod_agent.tools.leetcode import get_leetcode_potd, submit_leetcode_potd
    from ptod_agent.tools.tuf import get_tuf_potd, submit_tuf_potd

    if not settings.groq_api_key:
        raise ValueError("GROQ_API_KEY is not configured")

    tool_groups = {
        "leetcode": (get_leetcode_potd, submit_leetcode_potd),
        "gfg": (get_gfg_potd, submit_gfg_potd),
        "tuf": (get_tuf_potd, submit_tuf_potd),
    }
    requested = list(dict.fromkeys(platforms))
    if not requested:
        return {"results": []}

    effort_ladder = parse_effort_ladder(settings.llm_effort_ladder)
    llm_cache: dict[str, object] = {}
    semaphore = asyncio.Semaphore(max(1, settings.llm_max_concurrency))

    def _get_llm(effort: str):
        cached = llm_cache.get(effort)
        if cached is None:
            cached = build_llm(settings, effort)
            llm_cache[effort] = cached
        return cached

    async def _run_platform(platform: str) -> dict:
        started = time.perf_counter()
        title = ""
        slug = ""
        pair = tool_groups.get(platform)
        if pair is None:
            return {
                "platform": platform,
                "title": title,
                "slug": slug,
                "status": "error",
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "error": f"Unknown platform: {platform}",
            }

        fetch_tool, submit_tool = pair
        try:
            raw_problem = await fetch_tool.ainvoke({})
            problem = _safe_json(raw_problem)
            if not isinstance(problem, dict):
                raise TypeError("Invalid problem payload")
            if problem.get("status") == "error":
                raise RuntimeError(str(problem.get("error") or "Failed to fetch problem"))

            title = str(problem.get("title") or "")
            slug = str(problem.get("slug") or "")
            starter_code = str(problem.get("starter_code") or "")
            statement = compact_text(str(problem.get("statement") or ""), settings.prompt_max_statement_chars)

            attempts: list[dict] = []
            total_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
            has_usage = False
            last_submit: dict | None = None
            last_status = "error"
            last_effort = effort_ladder[0]
            last_syntax_ok = False
            last_code = ""
            last_error = ""
            last_verdict = ""

            for attempt_idx, effort in enumerate(effort_ladder):
                attempt_started = time.perf_counter()
                last_effort = effort

                if attempt_idx == 0:
                    user_prompt = f"Title: {title}\nStarter:\n{starter_code}\nProblem:\n{statement}"
                else:
                    user_prompt = _build_retry_prompt(title, starter_code, statement, last_verdict, last_code)

                messages = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=user_prompt)]
                llm = _get_llm(effort)

                async with semaphore:
                    ai_msg = await _invoke_llm_with_backoff(llm, messages, settings.llm_max_retries)

                usage = _extract_usage(ai_msg)
                if usage:
                    has_usage = True
                    for k in total_usage:
                        total_usage[k] += int(usage.get(k) or 0)

                raw_text = _message_text(ai_msg)
                code = extract_python_code(raw_text)
                candidate = code or raw_text
                if candidate.strip():
                    last_code = candidate

                val_res = _safe_json(await validate_python_code.ainvoke({"code": code}))
                if not isinstance(val_res, dict) or not val_res.get("ok"):
                    last_syntax_ok = False
                    last_status = "syntax_error"
                    last_error = (
                        str(val_res.get("error") or "Syntax error") if isinstance(val_res, dict) else "Syntax error"
                    )
                    token_cap = max(
                        settings.llm_max_completion_tokens,
                        EFFORT_MIN_COMPLETION_TOKENS.get(effort, 0),
                    )
                    if not candidate.strip() and usage and int(usage.get("output_tokens") or 0) >= token_cap:
                        last_error = f"empty code (token limit {token_cap} reached)"
                    if candidate.strip() or not last_verdict:
                        last_verdict = f"syntax_error: {last_error}"
                    attempts.append(
                        _make_attempt(effort, last_status, attempt_started, usage)
                    )
                    continue

                last_syntax_ok = True

                smoke_res = _safe_json(
                    await run_python_smoke_test.ainvoke(
                        {
                            "code": code,
                            "starter_code": starter_code,
                            "timeout_seconds": settings.local_test_timeout_seconds,
                        }
                    )
                )
                if not isinstance(smoke_res, dict) or not smoke_res.get("ok"):
                    last_status = "smoke_test_failed"
                    last_error = (
                        str(smoke_res.get("error") or "Smoke test failed")
                        if isinstance(smoke_res, dict)
                        else "Smoke test failed"
                    )
                    if last_verdict and "time limit" in last_verdict.lower():
                        last_verdict = f"{last_verdict}; latest attempt smoke_test_failed: {last_error}"
                    else:
                        last_verdict = f"smoke_test_failed: {last_error}"
                    attempts.append(
                        _make_attempt(effort, last_status, attempt_started, usage)
                    )
                    continue

                if platform == "leetcode":
                    submit_args = {
                        "slug": slug,
                        "question_id": str(problem.get("question_id") or ""),
                        "code": code,
                    }
                else:
                    submit_args = {
                        "slug": slug,
                        "problem_id": str(problem.get("problem_id") or ""),
                        "code": code,
                    }

                raw_submit = await submit_tool.ainvoke(submit_args)
                submit_result = _safe_json(raw_submit)
                last_submit = submit_result if isinstance(submit_result, dict) else {"result": submit_result}
                status = str(submit_result.get("status", "ok")) if isinstance(submit_result, dict) else "ok"
                last_status = status
                attempts.append(_make_attempt(effort, status, attempt_started, usage))

                if status == "dry_run" or status.lower() == "accepted":
                    last_error = ""
                    break
                if status in NON_RETRYABLE_STATUSES:
                    last_error = ""
                    break

                last_error = _extract_submit_error(submit_result)
                last_verdict = f"{status}: {last_error}" if last_error else status

            result = {
                "platform": platform,
                "title": title,
                "slug": slug,
                "status": last_status,
                "syntax_ok": last_syntax_ok,
                "reasoning_effort": last_effort,
                "attempts": attempts,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
            }
            if has_usage:
                result["usage"] = total_usage
            if last_submit is not None:
                result["submit"] = last_submit
            if last_status == "syntax_error":
                result["syntax_error"] = last_error
                result["code"] = last_code
            elif last_status == "smoke_test_failed":
                result["error"] = last_error
                result["code"] = last_code
            elif last_status == "error" and last_error:
                result["error"] = last_error
            return result
        except Exception as exc:  # noqa: BLE001
            return {
                "platform": platform,
                "title": title,
                "slug": slug,
                "status": "error",
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "error": str(exc),
            }

    results = await asyncio.gather(*(_run_platform(p) for p in requested))
    return {"results": list(results)}


def _build_retry_prompt(title: str, starter_code: str, statement: str, verdict: str, prev_code: str) -> str:
    parts = [
        f"Title: {title}",
        f"Starter:\n{starter_code}",
        f"Previous verdict/error: {verdict}",
    ]
    if "time limit" in verdict.lower():
        parts.append(
            "Optimization hint: Use a strictly faster algorithm/data structure "
            "(e.g., O(n log n), Fenwick tree, deque, or hash map instead of O(n^2))."
        )
    if prev_code:
        parts.append(f"Previous code:\n{prev_code[:2500]}")
    parts.append(f"Problem:\n{statement}")
    return "\n".join(parts)


def _make_attempt(effort: str, status: str, started: float, usage: dict | None) -> dict:
    entry: dict = {
        "effort": effort,
        "status": status,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    if usage:
        entry["usage"] = usage
    return entry


def _extract_submit_error(submit_result) -> str:
    if not isinstance(submit_result, dict):
        return ""
    extra = submit_result.get("error_message") or submit_result.get("error") or submit_result.get("detail")
    return compact_text(str(extra), 300) if extra else ""


async def _invoke_llm_with_backoff(llm, messages: list, max_retries: int):
    attempts = max(1, max_retries)
    for attempt in range(attempts):
        try:
            return await llm.ainvoke(messages)
        except Exception as exc:
            if not _is_rate_limit_error(exc) or attempt >= attempts - 1:
                raise
            delay = _retry_after_seconds(exc)
            if delay is None:
                delay = min(2.0**attempt, 30.0)
            await asyncio.sleep(delay)


def _is_rate_limit_error(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) == 429:
        return True
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) == 429:
        return True
    msg = str(exc).lower()
    return "429" in msg or "rate_limit" in msg or "rate limit" in msg


def _retry_after_seconds(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers:
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if raw is not None:
            try:
                return max(0.0, min(float(raw), 60.0))
            except (TypeError, ValueError):
                pass
    match = RETRY_IN_RE.search(str(exc))
    if match:
        minutes = int(match.group(1) or 0)
        amount = float(match.group(2))
        unit = match.group(3).lower()
        seconds = minutes * 60.0 + (amount / 1000.0 if unit == "ms" else amount)
        return max(0.0, min(seconds, 60.0))
    return None


def _extract_usage(msg) -> dict | None:
    meta = getattr(msg, "usage_metadata", None)
    if not isinstance(meta, dict):
        return None
    usage = {k: meta[k] for k in ("input_tokens", "output_tokens", "total_tokens") if k in meta}
    return usage or None


def _message_text(msg) -> str:
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return str(content or "")


def _safe_json(value):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return value
