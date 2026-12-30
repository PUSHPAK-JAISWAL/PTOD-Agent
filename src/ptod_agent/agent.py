import asyncio
import json
import re
import time

from ptod_agent.config import Settings
from ptod_agent.runtime import check_python_syntax, compact_text, extract_python_code

SYSTEM_PROMPT = (
    "Solve the coding problem in Python matching the starter signature. "
    "Output only valid Python code with minimal comments. No prose."
)

RETRY_IN_RE = re.compile(r"try again in\s+(?:(\d+)m)?(\d+(?:\.\d+)?)(ms|s)", re.IGNORECASE)


def build_llm(settings: Settings):
    from langchain_groq import ChatGroq

    return ChatGroq(
        model=settings.groq_model,
        temperature=0,
        api_key=settings.groq_api_key,
        max_retries=settings.llm_max_retries,
        reasoning_effort=settings.llm_reasoning_effort,
        model_kwargs={
            "include_reasoning": False,
            "max_completion_tokens": settings.llm_max_completion_tokens,
        },
    )


async def run_potd_agent_async(settings: Settings, platforms: list[str]) -> dict:
    from langchain_core.messages import HumanMessage, SystemMessage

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

    llm = build_llm(settings)
    semaphore = asyncio.Semaphore(max(1, settings.llm_max_concurrency))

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

            user_prompt = f"Title: {title}\nStarter:\n{starter_code}\nProblem:\n{statement}"
            messages = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=user_prompt)]

            async with semaphore:
                ai_msg = await _invoke_llm_with_backoff(llm, messages, settings.llm_max_retries)

            usage = _extract_usage(ai_msg)
            raw_text = _message_text(ai_msg)
            code = extract_python_code(raw_text)
            syntax_ok, syntax_error = check_python_syntax(code)
            if not syntax_ok:
                result = {
                    "platform": platform,
                    "title": title,
                    "slug": slug,
                    "status": "syntax_error",
                    "syntax_ok": False,
                    "syntax_error": syntax_error,
                    "code": raw_text,
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                }
                if usage:
                    result["usage"] = usage
                return result

            if platform == "leetcode":
                submit_args = {
                    "slug": slug,
                    "question_id": str(problem.get("question_id") or ""),
                    "code": code,
                }
            else:
                submit_args = {"slug": slug, "code": code}

            raw_submit = await submit_tool.ainvoke(submit_args)
            submit_result = _safe_json(raw_submit)
            status = submit_result.get("status", "ok") if isinstance(submit_result, dict) else "ok"
            if status == "error":
                error_msg = (
                    submit_result.get("error", "Submission error")
                    if isinstance(submit_result, dict)
                    else str(submit_result)
                )
                result = {
                    "platform": platform,
                    "title": title,
                    "slug": slug,
                    "status": "error",
                    "syntax_ok": True,
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    "error": str(error_msg),
                }
                if usage:
                    result["usage"] = usage
                return result

            result = {
                "platform": platform,
                "title": title,
                "slug": slug,
                "status": status,
                "syntax_ok": True,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "submit": submit_result,
            }
            if usage:
                result["usage"] = usage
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
