import asyncio
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from ptod_agent import agent
from ptod_agent.config import Settings, get_settings
from ptod_agent.main import _run_lock, app
from ptod_agent.platforms import gfg_client, leetcode_client, tuf_client
from ptod_agent.runtime import (
    check_python_syntax,
    compact_text,
    dry_run_override,
    extract_python_code,
    parse_effort_ladder,
    send_notification,
)
from ptod_agent.tools.code_check import run_python_smoke_test, validate_python_code


def _fake_async_client_cls(handler):
    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, **kwargs):
            return await handler("GET", url, kwargs)

        async def post(self, url, **kwargs):
            return await handler("POST", url, kwargs)

    return _FakeAsyncClient


def _json_response(status_code: int, payload, url: str = "https://example.test") -> httpx.Response:
    return httpx.Response(
        status_code,
        json=payload,
        request=httpx.Request("GET", url),
    )


def _text_response(status_code: int, text: str, url: str = "https://example.test") -> httpx.Response:
    return httpx.Response(
        status_code,
        text=text,
        request=httpx.Request("GET", url),
    )


@pytest.fixture(autouse=True)
def reset_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_health_does_not_import_langchain():
    script = (
        "import sys; "
        "from fastapi.testclient import TestClient; "
        "from ptod_agent.main import app; "
        "resp = TestClient(app).get('/health'); "
        "assert resp.status_code == 200; "
        "assert resp.json() == {'status': 'ok'}; "
        "assert 'langchain_groq' not in sys.modules"
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_run_requires_agent_secret(monkeypatch):
    monkeypatch.setenv("AGENT_SECRET", "top-secret")
    client = TestClient(app)

    assert client.post("/run", json={}).status_code == 401
    assert client.post("/run", json={}, headers={"X-Agent-Secret": "wrong"}).status_code == 401


def test_run_fails_closed_when_secret_unset(monkeypatch):
    monkeypatch.setenv("AGENT_SECRET", "")
    client = TestClient(app)
    assert client.post("/run", json={}).status_code == 500


def test_compact_text_collapses_and_truncates():
    assert compact_text("", 100) == ""
    assert compact_text("  hello   world\n\tfoo  ", 0) == ""
    assert compact_text("  hello   world\n\tfoo  ", 50) == "hello world foo"
    assert compact_text("alpha beta gamma delta", 12) == "alpha beta"
    assert compact_text("supercalifragilistic", 10) == "supercalif"


def test_extract_python_code_strips_fences():
    py_fenced = "Here is code:\n```python\ndef solve():\n    return 1\n```\n"
    assert extract_python_code(py_fenced) == "def solve():\n    return 1"

    multi_fenced = "```text\nignore\n```\n```py\nclass Solution:\n    pass\n```"
    assert extract_python_code(multi_fenced) == "class Solution:\n    pass"

    plain_fenced = "```\nx = 42\nprint(x)\n```"
    assert extract_python_code(plain_fenced) == "x = 42\nprint(x)"

    raw_code = "  def f(x):\n    return x + 1  "
    assert extract_python_code(raw_code) == "def f(x):\n    return x + 1"


def test_build_llm_config():
    defaults = Settings(_env_file=None, groq_api_key="test-key-not-real")
    assert defaults.llm_max_completion_tokens == 2000
    assert defaults.llm_effort_ladder == "low,medium,high"
    assert defaults.local_test_timeout_seconds == 2.0

    settings = Settings(
        _env_file=None,
        groq_api_key="test-key-not-real",
        groq_model="openai/gpt-oss-120b",
        llm_reasoning_effort="low",
        llm_max_completion_tokens=2000,
        llm_max_retries=3,
    )
    llm = agent.build_llm(settings)
    assert llm.reasoning_effort == "low"
    assert llm.model_kwargs["include_reasoning"] is False
    assert llm.model_kwargs["max_completion_tokens"] == 2000
    assert llm.reasoning_format is None
    assert llm.max_tokens is None
    assert llm.max_retries == 3

    llm_high = agent.build_llm(settings, "high")
    assert llm_high.reasoning_effort == "high"


@pytest.mark.anyio
async def test_run_potd_agent_parallel_concurrency_and_semaphore(monkeypatch):
    fetch_active = 0
    fetch_peak = 0
    fetch_all_entered = asyncio.Event()

    llm_active = 0
    llm_peak = 0

    def _make_fetch(platform: str):
        async def _fake_fetch(timeout: float = 30.0):
            nonlocal fetch_active, fetch_peak
            fetch_active += 1
            fetch_peak = max(fetch_peak, fetch_active)
            if fetch_active == 3:
                fetch_all_entered.set()
            await asyncio.wait_for(fetch_all_entered.wait(), timeout=2.0)
            fetch_active -= 1
            return {
                "platform": platform,
                "title": f"{platform} title",
                "slug": f"{platform}-slug",
                "question_id": "1" if platform == "leetcode" else "",
                "starter_code": "def solve():\n    pass",
                "statement": "Return 1.   Extra   spaces.",
                "status": "ok",
            }

        return _fake_fetch

    class _FakeLLM:
        async def ainvoke(self, messages):
            nonlocal llm_active, llm_peak
            llm_active += 1
            llm_peak = max(llm_peak, llm_active)
            await asyncio.sleep(0.05)
            llm_active -= 1
            return SimpleNamespace(content="```python\ndef solve():\n    return 1\n```")

    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _make_fetch("leetcode"))
    monkeypatch.setattr(gfg_client, "fetch_daily_problem", _make_fetch("gfg"))
    monkeypatch.setattr(tuf_client, "fetch_daily_problem", _make_fetch("tuf"))
    monkeypatch.setattr(agent, "build_llm", lambda settings, effort=None: _FakeLLM())

    settings = Settings(groq_api_key="dummy-key", llm_max_concurrency=2, dry_run=True)
    token = dry_run_override.set(True)
    try:
        result = await agent.run_potd_agent_async(settings, ["leetcode", "gfg", "tuf"])
    finally:
        dry_run_override.reset(token)

    assert fetch_peak == 3
    assert llm_peak == 2
    assert len(result["results"]) == 3
    for item in result["results"]:
        assert item["status"] == "dry_run"
        assert item["submit"]["submitted"] is False


@pytest.mark.anyio
async def test_run_potd_agent_isolates_platform_failure(monkeypatch):
    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Two Sum",
            "slug": "two-sum",
            "question_id": "1",
            "starter_code": "def solve():\n    pass",
            "statement": "Find two indices.",
            "status": "ok",
        }

    async def _gfg_fetch(timeout: float = 30.0):
        raise RuntimeError("GFG upstream timeout")

    async def _tuf_fetch(timeout: float = 30.0):
        return {
            "platform": "tuf",
            "title": "Subarrays",
            "slug": "subarrays",
            "starter_code": "def solve():\n    pass",
            "statement": "Count subarrays.",
            "status": "ok",
        }

    class _FakeLLM:
        async def ainvoke(self, messages):
            return SimpleNamespace(content="def solve():\n    return 0")

    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(gfg_client, "fetch_daily_problem", _gfg_fetch)
    monkeypatch.setattr(tuf_client, "fetch_daily_problem", _tuf_fetch)
    monkeypatch.setattr(agent, "build_llm", lambda settings, effort=None: _FakeLLM())

    settings = Settings(groq_api_key="dummy-key", llm_max_concurrency=2, dry_run=True)
    token = dry_run_override.set(True)
    try:
        result = await agent.run_potd_agent_async(settings, ["leetcode", "gfg", "tuf"])
    finally:
        dry_run_override.reset(token)

    by_platform = {item["platform"]: item for item in result["results"]}
    assert by_platform["leetcode"]["status"] == "dry_run"
    assert by_platform["tuf"]["status"] == "dry_run"
    assert by_platform["gfg"]["status"] == "error"
    assert "GFG upstream timeout" in by_platform["gfg"]["error"]


@pytest.mark.anyio
async def test_run_potd_agent_dry_run_uses_submit_tools(monkeypatch):
    captured_calls = []

    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Two Sum",
            "slug": "two-sum",
            "question_id": "1",
            "starter_code": "def solve():\n    pass",
            "statement": "Find two indices.",
            "status": "ok",
        }

    async def _fake_submit(**kwargs):
        captured_calls.append(kwargs)
        assert kwargs["dry_run"] is True
        return {"platform": "leetcode", "slug": kwargs["slug"], "status": "dry_run", "submitted": False}

    class _FakeLLM:
        async def ainvoke(self, messages):
            return SimpleNamespace(content="```python\nclass Solution:\n    pass\n```")

    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(leetcode_client, "submit_solution", _fake_submit)
    monkeypatch.setattr(agent, "build_llm", lambda settings, effort=None: _FakeLLM())

    settings = Settings(
        groq_api_key="dummy-key",
        leetcode_session="fake-session",
        leetcode_csrftoken="fake-csrf",
        dry_run=True,
    )
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setattr(
        "ptod_agent.tools.leetcode.get_settings",
        lambda: settings,
    )
    token = dry_run_override.set(True)
    try:
        result = await agent.run_potd_agent_async(settings, ["leetcode"])
    finally:
        dry_run_override.reset(token)

    assert len(captured_calls) == 1
    assert captured_calls[0]["slug"] == "two-sum"
    assert captured_calls[0]["question_id"] == "1"
    assert captured_calls[0]["code"] == "class Solution:\n    pass"
    assert json.dumps(result)
    assert result["results"][0]["status"] == "dry_run"
    assert result["results"][0]["submit"]["submitted"] is False


@pytest.mark.anyio
async def test_leetcode_submit_respects_dry_run():
    result = await leetcode_client.submit_solution(
        slug="two-sum",
        question_id="1",
        code="class Solution:\n    pass",
        session="fake",
        csrftoken="fake",
        dry_run=True,
    )
    assert result["status"] == "dry_run"
    assert result["submitted"] is False


@pytest.mark.anyio
async def test_leetcode_submit_checks_credentials():
    result = await leetcode_client.submit_solution(
        slug="two-sum",
        question_id="1",
        code="class Solution:\n    pass",
        dry_run=False,
    )
    assert result["status"] == "missing_credentials"
    assert result["submitted"] is False


@pytest.mark.anyio
async def test_gfg_and_tuf_submit_stubs_respect_dry_run():
    gfg_res = await gfg_client.submit_solution(slug="sample", code="pass", dry_run=True)
    tuf_res = await tuf_client.submit_solution(slug="sample", code="pass", dry_run=True)
    assert gfg_res["status"] == "dry_run"
    assert tuf_res["status"] == "dry_run"


def test_gfg_slug_parser():
    html = '<a href="https://www.geeksforgeeks.org/problems/bridge-and-torch-problem/1">Solve</a>'
    slug, url = gfg_client._find_slug_from_html(html)
    assert slug == "bridge-and-torch-problem"
    assert url == "https://www.geeksforgeeks.org/problems/bridge-and-torch-problem/1"


def test_tuf_slug_parser():
    html = '<a href="/practice/dsa/count-subarrays-with-given-sum">Solve Problem</a>'
    slug, url = tuf_client._find_slug_from_html(html)
    assert slug == "count-subarrays-with-given-sum"
    assert url == "https://takeuforward.org/practice/dsa/count-subarrays-with-given-sum"


def test_check_python_syntax():
    assert check_python_syntax("class Solution:\n    def f(self):\n        return 1\n") == (True, "")
    ok, err = check_python_syntax("def broken(:\n    pass")
    assert ok is False
    assert "line 1" in err
    assert check_python_syntax("   \n  ") == (False, "empty code")


@pytest.mark.anyio
async def test_agent_syntax_error_skips_submit(monkeypatch):
    submit_called = False

    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Two Sum",
            "slug": "two-sum",
            "question_id": "1",
            "starter_code": "def solve():\n    pass",
            "statement": "Find two indices.",
            "status": "ok",
        }

    async def _fake_submit(**kwargs):
        nonlocal submit_called
        submit_called = True
        return {"status": "dry_run", "submitted": False}

    class _FakeLLM:
        async def ainvoke(self, messages):
            return SimpleNamespace(
                content="```python\ndef broken(:\n    return 1\n```",
                usage_metadata={"input_tokens": 50, "output_tokens": 12, "total_tokens": 62},
            )

    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(leetcode_client, "submit_solution", _fake_submit)
    monkeypatch.setattr(agent, "build_llm", lambda settings, effort=None: _FakeLLM())

    settings = Settings(groq_api_key="dummy-key", llm_effort_ladder="low", dry_run=True)
    result = await agent.run_potd_agent_async(settings, ["leetcode"])
    item = result["results"][0]
    assert submit_called is False
    assert item["status"] == "syntax_error"
    assert item["syntax_ok"] is False
    assert "line 1" in item["syntax_error"]
    assert "def broken(:" in item["code"]
    assert item["usage"] == {"input_tokens": 50, "output_tokens": 12, "total_tokens": 62}


@pytest.mark.anyio
async def test_agent_retries_429_and_reports_usage(monkeypatch):
    calls = 0
    sleeps = []

    async def _fake_sleep(delay: float):
        sleeps.append(delay)

    class _RateLimitError(Exception):
        status_code = 429

    class _FakeLLM:
        async def ainvoke(self, messages):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise _RateLimitError("Rate limit reached. Please try again in 1.25s.")
            return SimpleNamespace(
                content="def solve():\n    return 42",
                usage_metadata={"input_tokens": 80, "output_tokens": 15, "total_tokens": 95},
            )

    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Sample",
            "slug": "sample",
            "question_id": "7",
            "starter_code": "def solve():\n    pass",
            "statement": "Return 42.",
            "status": "ok",
        }

    monkeypatch.setattr(agent.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(agent, "build_llm", lambda settings, effort=None: _FakeLLM())

    settings = Settings(groq_api_key="dummy-key", llm_max_retries=3, dry_run=True)
    token = dry_run_override.set(True)
    try:
        result = await agent.run_potd_agent_async(settings, ["leetcode"])
    finally:
        dry_run_override.reset(token)

    assert calls == 2
    assert sleeps == [1.25]
    item = result["results"][0]
    assert item["status"] == "dry_run"
    assert item["syntax_ok"] is True
    assert item["usage"] == {"input_tokens": 80, "output_tokens": 15, "total_tokens": 95}


def test_agent_retry_after_header_and_ms_message():
    resp = SimpleNamespace(headers={"retry-after": "3.5"})
    exc_header = SimpleNamespace(response=resp)
    assert agent._retry_after_seconds(exc_header) == 3.5

    exc_ms = Exception("Please try again in 500ms")
    assert agent._retry_after_seconds(exc_ms) == 0.5


@pytest.mark.anyio
async def test_leetcode_fetch_primary_graphql(monkeypatch):
    async def _handler(method, url, kwargs):
        assert method == "POST"
        assert url == leetcode_client.GRAPHQL_URL
        return _json_response(
            200,
            {
                "data": {
                    "activeDailyCodingChallengeQuestion": {
                        "date": "2026-12-30",
                        "link": "/problems/two-sum/",
                        "question": {
                            "questionId": "1",
                            "questionFrontendId": "1",
                            "title": "Two Sum",
                            "titleSlug": "two-sum",
                            "difficulty": "Easy",
                            "isPaidOnly": False,
                            "content": "<p>Find <b>two</b> numbers.</p>",
                            "exampleTestcaseList": ["[2,7,11,15]\n9"],
                            "codeSnippets": [
                                {"lang": "C++", "langSlug": "cpp", "code": "class Solution {};"},
                                {"lang": "Python3", "langSlug": "python3", "code": "class Solution:\n    pass"},
                            ],
                        },
                    }
                }
            },
            url=url,
        )

    monkeypatch.setattr(leetcode_client.httpx, "AsyncClient", _fake_async_client_cls(_handler))
    res = await leetcode_client.fetch_daily_problem()
    assert res["platform"] == "leetcode"
    assert res["slug"] == "two-sum"
    assert res["question_id"] == "1"
    assert res["starter_code"] == "class Solution:\n    pass"
    assert "Find" in res["statement"]


@pytest.mark.anyio
async def test_leetcode_fetch_records_fallback(monkeypatch):
    ops = []

    async def _handler(method, url, kwargs):
        op = kwargs["json"]["operationName"]
        ops.append(op)
        if op == "questionOfToday":
            return _json_response(200, {"data": {"activeDailyCodingChallengeQuestion": None}}, url=url)
        if op == "dailyCodingQuestionRecords":
            return _json_response(
                200,
                {
                    "data": {
                        "dailyCodingChallengeV2": {
                            "challenges": [
                                {
                                    "date": "2026-12-29",
                                    "link": "/problems/valid-parentheses/",
                                    "question": {
                                        "questionFrontendId": "20",
                                        "title": "Valid Parentheses",
                                        "titleSlug": "valid-parentheses",
                                    },
                                }
                            ]
                        }
                    }
                },
                url=url,
            )
        return _json_response(
            200,
            {
                "data": {
                    "question": {
                        "questionId": "20",
                        "questionFrontendId": "20",
                        "title": "Valid Parentheses",
                        "titleSlug": "valid-parentheses",
                        "difficulty": "Easy",
                        "isPaidOnly": False,
                        "content": "<p>Check brackets.</p>",
                        "exampleTestcaseList": [],
                        "codeSnippets": [
                            {"lang": "Python", "langSlug": "python", "code": "class Solution(object):\n    pass"}
                        ],
                    }
                }
            },
            url=url,
        )

    monkeypatch.setattr(leetcode_client.httpx, "AsyncClient", _fake_async_client_cls(_handler))
    res = await leetcode_client.fetch_daily_problem()
    assert ops == ["questionOfToday", "dailyCodingQuestionRecords", "questionData"]
    assert res["slug"] == "valid-parentheses"
    assert res["starter_code"] == "class Solution(object):\n    pass"


@pytest.mark.anyio
async def test_leetcode_submit_polling_403_and_non_json(monkeypatch):
    async def _no_sleep(_):
        return None

    monkeypatch.setattr(leetcode_client.asyncio, "sleep", _no_sleep)

    poll_count = 0

    async def _accepted_handler(method, url, kwargs):
        nonlocal poll_count
        if method == "POST":
            return _json_response(200, {"submission_id": 12345}, url=url)
        poll_count += 1
        if poll_count == 1:
            return _json_response(200, {"state": "PENDING"}, url=url)
        return _json_response(
            200,
            {
                "state": "SUCCESS",
                "status_msg": "Accepted",
                "status_runtime": "35 ms",
                "status_memory": "16.5 MB",
            },
            url=url,
        )

    monkeypatch.setattr(leetcode_client.httpx, "AsyncClient", _fake_async_client_cls(_accepted_handler))
    ok_res = await leetcode_client.submit_solution(
        slug="two-sum", question_id="1", code="pass", session="s", csrftoken="c", dry_run=False
    )
    assert ok_res["submitted"] is True
    assert ok_res["status"] == "Accepted"
    assert ok_res["submission_id"] == 12345
    assert poll_count == 2

    async def _forbidden_handler(method, url, kwargs):
        return _text_response(403, "Forbidden", url=url)

    monkeypatch.setattr(leetcode_client.httpx, "AsyncClient", _fake_async_client_cls(_forbidden_handler))
    blocked_res = await leetcode_client.submit_solution(
        slug="two-sum", question_id="1", code="pass", session="s", csrftoken="c", dry_run=False
    )
    assert blocked_res["status"] == "auth_expired"
    assert blocked_res["http_status"] == 403
    assert "action_required" in blocked_res
    assert blocked_res["submitted"] is False

    async def _unauth_handler(method, url, kwargs):
        return _text_response(401, "Unauthorized", url=url)

    monkeypatch.setattr(leetcode_client.httpx, "AsyncClient", _fake_async_client_cls(_unauth_handler))
    unauth_res = await leetcode_client.submit_solution(
        slug="two-sum", question_id="1", code="pass", session="s", csrftoken="c", dry_run=False
    )
    assert unauth_res["status"] == "auth_expired"
    assert unauth_res["http_status"] == 401
    assert "action_required" in unauth_res
    assert unauth_res["submitted"] is False

    poll_403_count = 0

    async def _poll_403_handler(method, url, kwargs):
        nonlocal poll_403_count
        if method == "POST":
            return _json_response(200, {"submission_id": 999}, url=url)
        poll_403_count += 1
        return _text_response(403, "Expired", url=url)

    monkeypatch.setattr(leetcode_client.httpx, "AsyncClient", _fake_async_client_cls(_poll_403_handler))
    poll_expired = await leetcode_client.submit_solution(
        slug="two-sum", question_id="1", code="pass", session="s", csrftoken="c", dry_run=False
    )
    assert poll_403_count == 1
    assert poll_expired["status"] == "auth_expired"
    assert poll_expired["http_status"] == 403
    assert "action_required" in poll_expired
    assert poll_expired["submitted"] is False

    async def _challenge_handler(method, url, kwargs):
        return _text_response(200, "<html>Just a moment... cf-chl-bypass</html>", url=url)

    monkeypatch.setattr(leetcode_client.httpx, "AsyncClient", _fake_async_client_cls(_challenge_handler))
    challenge_res = await leetcode_client.submit_solution(
        slug="two-sum", question_id="1", code="pass", session="s", csrftoken="c", dry_run=False
    )
    assert challenge_res["status"] == "blocked_by_challenge"
    assert "action_required" in challenge_res
    assert challenge_res["submitted"] is False

    async def _plain_html_handler(method, url, kwargs):
        return _text_response(200, "<html>Unexpected gateway page</html>", url=url)

    monkeypatch.setattr(leetcode_client.httpx, "AsyncClient", _fake_async_client_cls(_plain_html_handler))
    non_json_res = await leetcode_client.submit_solution(
        slug="two-sum", question_id="1", code="pass", session="s", csrftoken="c", dry_run=False
    )
    assert non_json_res["status"] == "unexpected_non_json_response"
    assert non_json_res["submitted"] is False


@pytest.mark.anyio
async def test_gfg_fetch_next_data_and_practiceapi_fallback(monkeypatch):
    next_payload = {
        "props": {
            "pageProps": {
                "initialState": {
                    "problemData": {
                        "allData": {
                            "probData": {
                                "problem_name": "Bridge and Torch",
                                "difficulty": "Medium",
                                "problem_question": "<p>Cross the bridge.</p><script>bad()</script>",
                                "extra": {
                                    "initial_user_func": {
                                        "python3": {"user_code": "class Solution:\n    def minTime(self, times): pass"}
                                    }
                                },
                            },
                            "metaData": {"problem_name": "Bridge and Torch"},
                        }
                    }
                }
            }
        }
    }
    html_with_next = (
        '<html><script id="__NEXT_DATA__">'
        + json.dumps(next_payload).replace("</", r"<\/")
        + "</script></html>"
    )

    async def _next_handler(method, url, kwargs):
        if url == gfg_client.POTD_API_URL:
            return _json_response(
                200,
                {
                    "problem_url": "https://www.geeksforgeeks.org/problems/bridge-and-torch-problem/1",
                    "problem_name": "Bridge and Torch",
                    "difficulty": "Medium",
                },
                url=url,
            )
        return _text_response(200, html_with_next, url=url)

    monkeypatch.setattr(gfg_client.httpx, "AsyncClient", _fake_async_client_cls(_next_handler))
    res = await gfg_client.fetch_daily_problem()
    assert res["slug"] == "bridge-and-torch-problem"
    assert res["title"] == "Bridge and Torch"
    assert "def minTime" in res["starter_code"]
    assert "bad()" not in res["statement"]

    called_urls = []

    async def _fallback_handler(method, url, kwargs):
        called_urls.append(url)
        if url == gfg_client.POTD_API_URL:
            return _text_response(500, "down", url=url)
        if url == gfg_client.POTD_URL:
            return _text_response(
                200,
                '<a href="https://www.geeksforgeeks.org/problems/sample-gfg/1">Solve</a>',
                url=url,
            )
        if url == "https://www.geeksforgeeks.org/problems/sample-gfg/1":
            return _text_response(200, "<html><body>Empty shell</body></html>", url=url)
        if url == gfg_client.PROBLEM_API_URL.format(slug="sample-gfg"):
            return _json_response(
                200,
                {
                    "results": {
                        "problem_name": "Sample GFG",
                        "difficulty": "Easy",
                        "problem_question": "<p>Compute answer.</p>",
                    }
                },
                url=url,
            )
        return _json_response(
            200,
            {
                "results": {
                    "extra": {"initial_user_func": {"python3": {"user_code": "def solve(n): pass"}}}
                }
            },
            url=url,
        )

    monkeypatch.setattr(gfg_client.httpx, "AsyncClient", _fake_async_client_cls(_fallback_handler))
    fb = await gfg_client.fetch_daily_problem()
    assert gfg_client.PROBLEM_API_URL.format(slug="sample-gfg") in called_urls
    assert gfg_client.METAINFO_URL.format(slug="sample-gfg") in called_urls
    assert fb["slug"] == "sample-gfg"
    assert fb["starter_code"] == "def solve(n): pass"


@pytest.mark.anyio
async def test_gfg_and_tuf_submit_missing_creds_and_not_implemented():
    assert (await gfg_client.submit_solution("s", "pass", problem_id="1", cookie="", dry_run=False))[
        "status"
    ] == "missing_credentials"
    assert (await gfg_client.submit_solution("s", "pass", problem_id="", cookie="c=1", dry_run=False))[
        "status"
    ] == "missing_problem_id"
    assert (await tuf_client.submit_solution("s", "pass", problem_id="1", cookie="", token="", dry_run=False))[
        "status"
    ] == "missing_credentials"
    assert (await tuf_client.submit_solution("s", "pass", problem_id="", token="tok", dry_run=False))[
        "status"
    ] == "missing_problem_id"


@pytest.mark.anyio
async def test_gfg_submit_and_poll_flow(monkeypatch):
    calls = []
    poll_responses = [
        _json_response(200, {"status": "QUEUED", "view_mode": ""}),
        _json_response(200, {"status": "SUCCESS", "view_mode": "correct", "message": ""}),
    ]

    async def _handler(method, url, kwargs):
        calls.append((method, url, kwargs))
        if "submit/compile" in url:
            return _json_response(200, {"results": {"submission_id": "gfg-sub-1"}}, url=url)
        return poll_responses.pop(0)

    async def _noop_sleep(_):
        return None

    monkeypatch.setattr(gfg_client.httpx, "AsyncClient", _fake_async_client_cls(_handler))
    monkeypatch.setattr(gfg_client.asyncio, "sleep", _noop_sleep)

    res = await gfg_client.submit_solution(
        slug="card-rotation5834",
        code="class Solution:\n    pass",
        problem_id="704864",
        cookie="gfg=ok",
        dry_run=False,
    )
    assert res["status"] == "Accepted"
    assert res["judge_status"] == "SUCCESS"
    assert res["submitted"] is True
    assert res["submission_id"] == "gfg-sub-1"
    assert calls[0][1] == gfg_client.SUBMIT_URL.format(slug="card-rotation5834")
    assert calls[0][2]["files"]["language"] == (None, "python3")
    assert calls[0][2]["files"]["request_type"] == (None, "solutionCheck")
    assert calls[1][1] == gfg_client.POLL_URL
    assert calls[1][2]["files"]["pid"] == (None, "704864")

    async def _tle_handler(method, url, kwargs):
        if "submit/compile" in url:
            return _json_response(200, {"results": {"submission_id": "gfg-sub-tle"}}, url=url)
        return _json_response(
            200,
            {
                "status": "SUCCESS",
                "view_mode": "runtime",
                "message": {"error": "Time limit exceeded", "file_output": "HUGE_BLOB"},
            },
        )

    monkeypatch.setattr(gfg_client.httpx, "AsyncClient", _fake_async_client_cls(_tle_handler))
    tle = await gfg_client.submit_solution("s", "pass", problem_id="704864", cookie="ok", dry_run=False)
    assert tle["status"] == "Time limit exceeded"
    assert tle["judge_status"] == "SUCCESS"
    assert "HUGE_BLOB" not in json.dumps(tle)

    async def _expired_handler(method, url, kwargs):
        return _text_response(403, "Forbidden", url=url)

    monkeypatch.setattr(gfg_client.httpx, "AsyncClient", _fake_async_client_cls(_expired_handler))
    exp = await gfg_client.submit_solution("s", "pass", problem_id="1", cookie="old", dry_run=False)
    assert exp["status"] == "auth_expired"
    assert exp["submitted"] is False


@pytest.mark.anyio
async def test_tuf_submit_and_poll_flow(monkeypatch):
    calls = []
    poll_responses = [
        _json_response(200, {"success": True, "data": {"completed": False, "status": "Running"}}),
        _json_response(
            200,
            {
                "success": True,
                "data": {
                    "completed": True,
                    "status": "Accepted",
                    "passed_test_cases": 10,
                    "total_test_cases": 10,
                    "time": "12 ms",
                    "memory": "14 MB",
                },
            },
        ),
    ]

    async def _handler(method, url, kwargs):
        calls.append((method, url, kwargs))
        if method == "POST":
            return _json_response(200, {"success": True, "data": {"submission_id": "tuf-sub-1"}}, url=url)
        return poll_responses.pop(0)

    async def _noop_sleep(_):
        return None

    monkeypatch.setattr(tuf_client.httpx, "AsyncClient", _fake_async_client_cls(_handler))
    monkeypatch.setattr(tuf_client.asyncio, "sleep", _noop_sleep)

    res = await tuf_client.submit_solution(
        slug="binary-subarrays-with-sum",
        code="class Solution:\n    pass",
        problem_id="923",
        cookie="tuf=ok",
        dry_run=False,
    )
    assert res["status"] == "Accepted"
    assert res["submitted"] is True
    assert res["passed_test_cases"] == 10
    assert res["total_test_cases"] == 10
    assert calls[0][1] == tuf_client.SUBMIT_URL
    assert calls[0][2]["json"]["language"] == "python"
    assert calls[0][2]["json"]["mode"] == "dsa_practice"
    assert calls[0][2]["json"]["problem_id"] == "923"
    assert "Idempotency-Key" in calls[0][2]["headers"]
    assert calls[1][1] == tuf_client.POLL_URL
    assert calls[1][2]["params"]["submission_id"] == "tuf-sub-1"

    async def _expired_handler(method, url, kwargs):
        return _text_response(401, "Unauthorized", url=url)

    monkeypatch.setattr(tuf_client.httpx, "AsyncClient", _fake_async_client_cls(_expired_handler))
    exp = await tuf_client.submit_solution("s", "pass", problem_id="923", cookie="old", dry_run=False)
    assert exp["status"] == "auth_expired"
    assert exp["submitted"] is False


@pytest.mark.anyio
async def test_tuf_fetch_daily_problem(monkeypatch):
    listing_html = '<a href="/practice/dsa/group-words-by-anagrams">Solve</a>'
    prob_html = (
        "<html><body><main>"
        "<h1>Group Words by Anagrams</h1>"
        "<p>Companies</p>"
        "<p>Still unsure what the problem is asking?</p>"
        "<p>Promo text</p>"
        "<p>Explain problem</p>"
        "<p>Group all anagrams together.</p>"
        "<p>Fun Facts</p>"
        "<p>Trivia ignored.</p>"
        "</main>"
        r'<script>self.__next_f.push([1,"{\"problemId\":\"923\",\"starterCodeByLanguage\":{\"python\":\"class Solution:\\n    def groupAnagrams(self, strs):\\n        pass\"}}"])</script>'
        "</body></html>"
    )

    async def _handler(method, url, kwargs):
        if url == tuf_client.POTD_URL:
            return _text_response(200, listing_html, url=url)
        return _text_response(200, prob_html, url=url)

    monkeypatch.setattr(tuf_client.httpx, "AsyncClient", _fake_async_client_cls(_handler))
    res = await tuf_client.fetch_daily_problem()
    assert res["platform"] == "tuf"
    assert res["problem_id"] == "923"
    assert res["slug"] == "group-words-by-anagrams"
    assert res["title"] == "Group Words by Anagrams"
    assert "Group all anagrams together." in res["statement"]
    assert "Promo text" not in res["statement"]
    assert "Trivia ignored." not in res["statement"]
    assert "def groupAnagrams(self, strs):" in res["starter_code"]


def test_get_potd_routes(monkeypatch):
    async def _ok_fetch(timeout: float = 30.0):
        return {"platform": "leetcode", "slug": "two-sum", "title": "Two Sum"}

    async def _fail_fetch(timeout: float = 30.0):
        raise RuntimeError("upstream down")

    client = TestClient(app)

    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _ok_fetch)
    ok = client.get("/potd/leetcode")
    assert ok.status_code == 200
    assert ok.json()["slug"] == "two-sum"

    assert client.get("/potd/unknown").status_code == 422

    monkeypatch.setattr(gfg_client, "fetch_daily_problem", _fail_fetch)
    err = client.get("/potd/gfg")
    assert err.status_code == 502
    assert "upstream down" in err.json()["detail"]


@pytest.mark.anyio
async def test_run_returns_409_when_locked(monkeypatch):
    monkeypatch.setenv("AGENT_SECRET", "top-secret")
    await _run_lock.acquire()
    try:
        client = TestClient(app)
        resp = client.post("/run", json={"platforms": ["leetcode"]}, headers={"X-Agent-Secret": "top-secret"})
        assert resp.status_code == 409
    finally:
        _run_lock.release()


@pytest.mark.anyio
async def test_agent_passes_question_id_when_live(monkeypatch):
    captured = {}

    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Two Sum",
            "slug": "two-sum",
            "question_id": "42",
            "starter_code": "class Solution:\n    pass",
            "statement": "Find indices.",
        }

    async def _fake_submit(**kwargs):
        captured.update(kwargs)
        assert kwargs["dry_run"] is False
        return {"platform": "leetcode", "slug": kwargs["slug"], "status": "Accepted", "submitted": True}

    class _FakeLLM:
        async def ainvoke(self, messages):
            return SimpleNamespace(content="class Solution:\n    def solve(self):\n        return 1")

    settings = Settings(
        groq_api_key="dummy-key",
        leetcode_session="fake-sess",
        leetcode_csrftoken="fake-csrf",
        dry_run=False,
    )
    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(leetcode_client, "submit_solution", _fake_submit)
    monkeypatch.setattr(agent, "build_llm", lambda s, effort=None: _FakeLLM())
    monkeypatch.setattr("ptod_agent.tools.leetcode.get_settings", lambda: settings)

    token = dry_run_override.set(False)
    try:
        result = await agent.run_potd_agent_async(settings, ["leetcode"])
    finally:
        dry_run_override.reset(token)

    assert captured["question_id"] == "42"
    assert captured["slug"] == "two-sum"
    assert captured["session"] == "fake-sess"
    assert captured["csrftoken"] == "fake-csrf"
    assert result["results"][0]["status"] == "Accepted"


@pytest.mark.anyio
async def test_send_notification_summary_empty_and_error(monkeypatch):
    posted = []

    async def _ok_handler(method, url, kwargs):
        posted.append((url, kwargs["json"]))
        return _text_response(204, "", url=url)

    monkeypatch.setattr("ptod_agent.runtime.httpx.AsyncClient", _fake_async_client_cls(_ok_handler))

    assert await send_notification("", [{"platform": "leetcode", "status": "dry_run"}], dry_run=True) is False
    assert posted == []

    results = [
        {
            "platform": "leetcode",
            "slug": "two-sum",
            "status": "auth_expired",
            "submit": {
                "action_required": "Refresh LEETCODE_SESSION and LEETCODE_CSRFTOKEN",
                "code": "SECRET_GENERATED_CODE_SHOULD_NOT_LEAK",
            },
        },
        {"platform": "gfg", "slug": "bridge", "status": "dry_run", "submit": {"code": "ALSO_HIDDEN"}},
    ]
    assert await send_notification("https://hooks.example.test/abc", results, dry_run=False) is True
    assert len(posted) == 1
    content = posted[0][1]["content"]
    assert "[ALERT]" in content
    assert "auth_expired" in content
    assert "Refresh LEETCODE_SESSION" in content
    assert "scripts/update_tokens.py --sync-render" in content
    assert "SECRET_GENERATED_CODE_SHOULD_NOT_LEAK" not in content
    assert "ALSO_HIDDEN" not in content

    posted.clear()
    missing_results = [{"platform": "gfg", "slug": "bridge", "status": "missing_credentials"}]
    assert await send_notification("https://hooks.example.test/abc", missing_results, dry_run=False) is True
    assert "scripts/update_tokens.py --sync-render" in posted[0][1]["content"]

    async def _fail_handler(method, url, kwargs):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr("ptod_agent.runtime.httpx.AsyncClient", _fake_async_client_cls(_fail_handler))
    assert await send_notification("https://hooks.example.test/abc", results, dry_run=False) is False


def _load_update_tokens_module():
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "update_tokens.py"
    spec = importlib.util.spec_from_file_location("update_tokens", script_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_update_env_file_preserves_comments_and_unrelated_keys(tmp_path):
    mod = _load_update_tokens_module()
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# header comment\n"
        "GROQ_API_KEY=keep-groq\n"
        "AGENT_SECRET=keep-secret\n"
        "DRY_RUN=true\n"
        "\n"
        "LEETCODE_SESSION=old-session\n"
        "GFG_COOKIE=old-gfg\n",
        encoding="utf-8",
    )

    changed = mod.update_env_file(
        env_file,
        {
            "LEETCODE_SESSION": "new-session",
            "LEETCODE_CSRFTOKEN": "new-csrf",
            "GFG_COOKIE": "",
            "TUF_COOKIE": "a=1; b=2",
        },
    )

    assert changed == ["LEETCODE_SESSION", "LEETCODE_CSRFTOKEN", "TUF_COOKIE"]
    text = env_file.read_text(encoding="utf-8")
    assert "# header comment" in text
    assert "GROQ_API_KEY=keep-groq" in text
    assert "AGENT_SECRET=keep-secret" in text
    assert "DRY_RUN=true" in text
    assert "LEETCODE_SESSION=new-session" in text
    assert "GFG_COOKIE=old-gfg" in text
    assert "LEETCODE_CSRFTOKEN=new-csrf" in text
    assert 'TUF_COOKIE="a=1; b=2"' in text


def test_sync_render_env_vars_per_key_and_deploy_flag(monkeypatch):
    mod = _load_update_tokens_module()
    calls = []

    class _FakeSyncClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def put(self, url, **kwargs):
            calls.append(("PUT", url, kwargs.get("json"), kwargs.get("headers")))
            return _json_response(200, {"key": url.rsplit("/", 1)[-1]}, url=url)

        def post(self, url, **kwargs):
            calls.append(("POST", url, kwargs.get("json"), kwargs.get("headers")))
            return _json_response(201, {"id": "dep-1"}, url=url)

    monkeypatch.setattr(mod.httpx, "Client", _FakeSyncClient)

    res_no_deploy = mod.sync_render_env_vars(
        "srv-123",
        "api-key-test",
        {"LEETCODE_SESSION": "sess-1", "GFG_COOKIE": "", "LEETCODE_CSRFTOKEN": "csrf-1"},
        trigger_deploy=False,
    )
    assert len(res_no_deploy) == 2
    assert all(r["ok"] for r in res_no_deploy)
    assert [c[0] for c in calls] == ["PUT", "PUT"]
    assert calls[0][1] == "https://api.render.com/v1/services/srv-123/env-vars/LEETCODE_SESSION"
    assert calls[0][2] == {"value": "sess-1"}
    assert calls[1][1] == "https://api.render.com/v1/services/srv-123/env-vars/LEETCODE_CSRFTOKEN"
    assert all(not c[1].endswith("/env-vars") for c in calls)

    calls.clear()
    res_with_deploy = mod.sync_render_env_vars(
        "srv-123",
        "api-key-test",
        {"LEETCODE_SESSION": "sess-1"},
        trigger_deploy=True,
    )
    assert len(res_with_deploy) == 2
    assert [c[0] for c in calls] == ["PUT", "POST"]
    assert calls[1][1] == "https://api.render.com/v1/services/srv-123/deploys"


def test_verify_leetcode_session(monkeypatch):
    mod = _load_update_tokens_module()
    responses = [
        _json_response(200, {"data": {"userStatus": {"isSignedIn": True, "username": "coder123"}}}),
        _json_response(200, {"data": {"userStatus": {"isSignedIn": False, "username": ""}}}),
        _text_response(403, "Forbidden"),
    ]

    class _FakeSyncClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, **kwargs):
            return responses.pop(0)

    monkeypatch.setattr(mod.httpx, "Client", _FakeSyncClient)

    assert mod.verify_leetcode_session("s", "c") == (True, "coder123")
    ok_expired, reason_expired = mod.verify_leetcode_session("s", "c")
    assert ok_expired is False
    assert "expired" in reason_expired.lower() or "invalid" in reason_expired.lower()
    ok_http, reason_http = mod.verify_leetcode_session("s", "c")
    assert ok_http is False
    assert "403" in reason_http


def _load_capture_session_module():
    repo_root = str(Path(__file__).resolve().parent.parent)
    added = repo_root not in sys.path
    if added:
        sys.path.insert(0, repo_root)
    try:
        script_path = Path(repo_root) / "scripts" / "capture_session.py"
        spec = importlib.util.spec_from_file_location("capture_session", script_path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if added and repo_root in sys.path:
            sys.path.remove(repo_root)


def test_capture_session_imports_without_playwright():
    script = (
        "import sys; "
        "import scripts.capture_session; "
        "assert 'playwright' not in sys.modules"
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_capture_should_capture_request():
    mod = _load_capture_session_module()
    assert mod.should_capture_request("POST", "https://leetcode.com/problems/two-sum/submit/") is True
    assert mod.should_capture_request("POST", "https://practiceapi.geeksforgeeks.org/api/latest/submit/") is True
    assert mod.should_capture_request("GET", "https://leetcode.com/submissions/detail/1/check/") is True
    assert mod.should_capture_request("GET", "https://backend-go.takeuforward.org/api/v1/auth/me") is True
    assert mod.should_capture_request("GET", "https://www.geeksforgeeks.org/api/metainfo/sample") is True
    assert mod.should_capture_request("GET", "https://leetcode.com/problemset/") is False

    assert mod.should_capture_request("POST", "https://www.facebook.com/tr/") is False
    assert mod.should_capture_request("POST", "https://www.google-analytics.com/g/collect") is False
    assert mod.should_capture_request("POST", "https://www.clarity.ms/collect") is False
    assert mod.should_capture_request("POST", "https://www.google.com/recaptcha/api2/reload") is False
    assert mod.should_capture_request("POST", "https://challenges.cloudflare.com/turnstile/v0/api") is False


def test_capture_filter_cookie_header():
    mod = _load_capture_session_module()
    cookies = [
        {"domain": ".geeksforgeeks.org", "name": "session_id", "value": "abc"},
        {"domain": "practice.geeksforgeeks.org", "name": "gfg_csrf", "value": "xyz"},
        {"domain": ".geeksforgeeks.org", "name": "_ga", "value": "track1"},
        {"domain": ".geeksforgeeks.org", "name": "_ga_12345", "value": "track2"},
        {"domain": ".geeksforgeeks.org", "name": "_fbp", "value": "track3"},
        {"domain": ".geeksforgeeks.org", "name": "_clck", "value": "track4"},
        {"domain": ".geeksforgeeks.org", "name": "g_state", "value": "track5"},
        {"domain": ".leetcode.com", "name": "LEETCODE_SESSION", "value": "wrong-domain"},
    ]
    header = mod.filter_cookie_header(cookies, "geeksforgeeks.org")
    assert header == "session_id=abc; gfg_csrf=xyz"
    assert "_ga" not in header
    assert "_fbp" not in header
    assert "_clck" not in header
    assert "g_state" not in header
    assert "wrong-domain" not in header


def test_capture_extract_json_keys_no_secret_values():
    mod = _load_capture_session_module()
    payload = {
        "typed_code": "SECRET_CODE_VALUE",
        "results": {"submission_id": "SECRET_SUB_ID", "count": 3, "ok": True, "err": None},
        "items": [{"nested": "SECRET_NESTED"}],
    }
    schema = mod.extract_json_keys(payload)
    serialized = json.dumps(schema)
    assert schema["typed_code"] == "str"
    assert schema["results"] == {"submission_id": "str", "count": "int", "ok": "bool", "err": "null"}
    assert schema["items"] == ["dict"]
    assert mod.extract_json_keys({"a": {"b": ["SECRET_DEEP"]}}) == {"a": {"b": ["<item>"]}}
    assert "SECRET_CODE_VALUE" not in serialized
    assert "SECRET_SUB_ID" not in serialized
    assert "SECRET_NESTED" not in serialized


def test_capture_sanitize_exchange_strips_all_values():
    mod = _load_capture_session_module()
    entry = mod.sanitize_exchange(
        method="post",
        url="https://practiceapi.geeksforgeeks.org/api/submit?token=SUPER_SECRET_QS&page=1",
        status=200,
        req_headers={
            "Authorization": "Bearer SUPER_SECRET_BEARER",
            "Cookie": "session=SUPER_SECRET_COOKIE",
            "X-CSRFToken": "SUPER_SECRET_CSRF",
            "Content-Type": "application/json",
        },
        req_body=json.dumps({"code": "SECRET_CODE", "lang": "python3"}),
        resp_body=json.dumps({"results": {"submission_id": "123456"}}),
    )
    serialized = json.dumps(entry)
    assert entry["method"] == "POST"
    assert entry["status"] == 200
    assert entry["request_header_names"] == ["authorization", "content-type", "cookie", "x-csrftoken"]
    assert entry["auth_headers_present"] == ["authorization", "cookie", "x-csrftoken"]
    assert entry["request_body_keys"] == {"code": "str", "lang": "str"}
    assert entry["response_body_keys"] == {"results": {"submission_id": "str"}}
    assert "token=%3Credacted%3E" in entry["url"]
    assert "page=1" in entry["url"]
    for leaked in (
        "SUPER_SECRET_QS",
        "SUPER_SECRET_BEARER",
        "SUPER_SECRET_COOKIE",
        "SUPER_SECRET_CSRF",
        "SECRET_CODE",
        "123456",
    ):
        assert leaked not in serialized


def _load_import_curl_module():
    repo_root = str(Path(__file__).resolve().parent.parent)
    added = repo_root not in sys.path
    if added:
        sys.path.insert(0, repo_root)
    try:
        script_path = Path(repo_root) / "scripts" / "import_curl.py"
        spec = importlib.util.spec_from_file_location("import_curl", script_path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if added and repo_root in sys.path:
            sys.path.remove(repo_root)


def test_import_curl_parses_and_redacts(tmp_path):
    mod = _load_import_curl_module()
    raw = (
        "curl 'https://practiceapi.geeksforgeeks.org/api/latest/problems/foo/submit/' \\\n"
        "  -H 'content-type: application/json' \\\n"
        "  -H 'cookie: sessionid=gfg-secret; _ga=drop-me' \\\n"
        "  --data-raw '{\"code\":\"class Solution: pass\",\"language\":\"python3\"}'"
    )
    parsed = mod.parse_curl_command(raw)
    assert parsed["method"] == "POST"
    assert "practiceapi.geeksforgeeks.org" in parsed["url"]
    assert mod.extract_tokens_from_curl(parsed) == {"GFG_COOKIE": "sessionid=gfg-secret"}

    env_path = tmp_path / ".env"
    env_path.write_text("GROQ_API_KEY=keep\n", encoding="utf-8")
    summary_path = tmp_path / "summary.json"
    result = mod.import_curl(raw, env_path, summary_path, skip_verify=True)
    assert result["updated_keys"] == ["GFG_COOKIE"]
    assert "GFG_COOKIE=sessionid=gfg-secret" in env_path.read_text(encoding="utf-8")
    assert "GROQ_API_KEY=keep" in env_path.read_text(encoding="utf-8")

    summary_text = summary_path.read_text(encoding="utf-8")
    assert "gfg-secret" not in summary_text
    assert "class Solution" not in summary_text
    assert '"language": "str"' in summary_text


def test_import_curl_extracts_leetcode_and_tuf_tokens():
    mod = _load_import_curl_module()
    lc_raw = (
        "curl 'https://leetcode.com/problems/two-sum/submit/' "
        "-H 'x-csrftoken: lc-csrf-hdr' "
        "-H 'cookie: LEETCODE_SESSION=lc-sess; csrftoken=lc-csrf-cookie'"
    )
    assert mod.extract_tokens_from_curl(mod.parse_curl_command(lc_raw)) == {
        "LEETCODE_SESSION": "lc-sess",
        "LEETCODE_CSRFTOKEN": "lc-csrf-cookie",
    }

    tuf_raw = (
        "curl 'https://backend-go.takeuforward.org/api/v1/submit' "
        "-H 'authorization: Bearer tuf-jwt-secret' "
        "-H 'cookie: tuf_sid=abc; _fbp=drop'"
    )
    assert mod.extract_tokens_from_curl(mod.parse_curl_command(tuf_raw)) == {
        "TUF_COOKIE": "tuf_sid=abc",
    }


def test_import_curl_windows_cmd_tuf_format():
    mod = _load_import_curl_module()
    raw = (
        'curl --url ^"https://backend-go.takeuforward.org/api/v1/plus/judge/submit^" ^\n'
        '  -H ^"content-type: application/json^" ^\n'
        '  -b ^"_ga=GA1.1.1; session_token=fake.jwt.sig; __gads=drop; FCCDCF=^%^5B^%^5D^" ^\n'
        '  -H ^"sec-ch-ua: ^\\^"Chromium^\\^";v=^\\^"158^\\^"^" ^\n'
        '  --data-raw ^"^{^\\^"usercode^\\^":^\\^"class Solution ^{^\\^\\n return 1;^}^\\^",^\\^"problem_id^\\^":^\\^"924^\\^"^}^"'
    )
    parsed = mod.parse_curl_command(raw)
    assert parsed["method"] == "POST"
    assert parsed["url"] == "https://backend-go.takeuforward.org/api/v1/plus/judge/submit"
    assert mod.extract_tokens_from_curl(parsed) == {"TUF_COOKIE": "session_token=fake.jwt.sig"}


def test_discover_chrome_cdp_url(tmp_path):
    mod = _load_capture_session_module()
    port_file = tmp_path / "DevToolsActivePort"
    port_file.write_text("9222\n/devtools/browser/abc-123\n", encoding="utf-8")
    assert mod.discover_chrome_cdp_url(port_file) == "ws://127.0.0.1:9222/devtools/browser/abc-123"
    assert mod.discover_chrome_cdp_url(tmp_path / "missing") is None


def test_tuf_prefers_today_potd_over_archive_link():
    html = (
        '<a href="/practice/dsa/yesterday-archive">Yesterday</a>'
        r'<script>self.__next_f.push([1,"{\"tracks\":[{\"problem\":{\"problemId\":923,\"slug\":\"binary-subarrays-with-sum\"}}],\"queryKey\":[\"potd\",\"today\",\"dsa\"]}"])</script>'
    )
    slug, url, pid = tuf_client._find_today_potd_from_html(html)
    assert slug == "binary-subarrays-with-sum"
    assert url == "https://takeuforward.org/practice/dsa/binary-subarrays-with-sum"
    assert pid == "923"


def test_parse_effort_ladder():
    assert parse_effort_ladder("low,medium,high") == ("low", "medium", "high")
    assert parse_effort_ladder(" HIGH , low, high, bogus, medium , low ") == ("high", "low", "medium")
    assert parse_effort_ladder("") == ("low", "medium", "high")
    assert parse_effort_ladder("invalid,nope") == ("low", "medium", "high")


@pytest.mark.anyio
async def test_validate_python_code_tool():
    ok_res = json.loads(await validate_python_code.ainvoke({"code": "class Solution:\n    pass\n"}))
    assert ok_res == {"ok": True, "error": ""}

    bad_res = json.loads(await validate_python_code.ainvoke({"code": "def broken(:\n    pass"}))
    assert bad_res["ok"] is False
    assert "line 1" in bad_res["error"]

    empty_res = json.loads(await validate_python_code.ainvoke({"code": "   "}))
    assert empty_res == {"ok": False, "error": "empty code"}


@pytest.mark.anyio
async def test_run_python_smoke_test_tool(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "super-secret-env-should-be-hidden")

    valid_code = (
        "class Solution:\n"
        "    def solve(self, nums: List[int]) -> int:\n"
        "        return sum(nums)\n"
    )
    starter = "class Solution:\n    def solve(self, nums: List[int]) -> int:\n"
    ok_res = json.loads(await run_python_smoke_test.ainvoke({"code": valid_code, "starter_code": starter}))
    assert ok_res == {"ok": True, "error": ""}

    crash_code = "raise RuntimeError('boom on import')\n"
    crash_res = json.loads(await run_python_smoke_test.ainvoke({"code": crash_code}))
    assert crash_res["ok"] is False
    assert "boom on import" in crash_res["error"]

    timeout_code = "import time\ntime.sleep(5)\n"
    timeout_res = json.loads(
        await run_python_smoke_test.ainvoke({"code": timeout_code, "timeout_seconds": 0.5})
    )
    assert timeout_res["ok"] is False
    assert "timed out" in timeout_res["error"].lower()

    env_leak_check = (
        "import os\n"
        "if os.environ.get('GROQ_API_KEY'):\n"
        "    raise RuntimeError('LEAKED')\n"
        "class Solution:\n"
        "    pass\n"
    )
    env_res = json.loads(await run_python_smoke_test.ainvoke({"code": env_leak_check}))
    assert env_res == {"ok": True, "error": ""}


@pytest.mark.anyio
async def test_agent_escalation_happy_path_single_call(monkeypatch):
    efforts = []

    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Two Sum",
            "slug": "two-sum",
            "question_id": "1",
            "starter_code": "class Solution:\n    def twoSum(self, nums: List[int], target: int) -> List[int]:\n",
            "statement": "Find two indices.",
        }

    async def _fake_submit(**kwargs):
        return {"platform": "leetcode", "slug": kwargs["slug"], "status": "Accepted", "submitted": True}

    def _build(settings, effort=None):
        efforts.append(effort)

        class _FakeLLM:
            async def ainvoke(self, messages):
                return SimpleNamespace(
                    content=(
                        "class Solution:\n"
                        "    def twoSum(self, nums: List[int], target: int) -> List[int]:\n"
                        "        return [0, 1]\n"
                    ),
                    usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
                )

        return _FakeLLM()

    settings = Settings(groq_api_key="dummy-key", leetcode_session="s", leetcode_csrftoken="c", dry_run=False)
    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(leetcode_client, "submit_solution", _fake_submit)
    monkeypatch.setattr(agent, "build_llm", _build)
    monkeypatch.setattr("ptod_agent.tools.leetcode.get_settings", lambda: settings)

    token = dry_run_override.set(False)
    try:
        res = await agent.run_potd_agent_async(settings, ["leetcode"])
    finally:
        dry_run_override.reset(token)

    item = res["results"][0]
    assert efforts == ["low"]
    assert item["status"] == "Accepted"
    assert item["reasoning_effort"] == "low"
    assert len(item["attempts"]) == 1
    assert item["usage"] == {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}


@pytest.mark.anyio
async def test_agent_escalation_tle_retries_medium_and_stops(monkeypatch):
    llm_calls = []
    submit_count = 0

    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Slow Problem",
            "slug": "slow-problem",
            "question_id": "9",
            "starter_code": "class Solution:\n    def solve(self, nums: List[int]) -> int:\n",
            "statement": "Compute efficiently.",
        }

    async def _fake_submit(**kwargs):
        nonlocal submit_count
        submit_count += 1
        if submit_count == 1:
            return {
                "platform": "leetcode",
                "slug": kwargs["slug"],
                "status": "Time limit exceeded",
                "error_message": "Time limit exceeded on hidden test",
                "submitted": True,
            }
        return {"platform": "leetcode", "slug": kwargs["slug"], "status": "Accepted", "submitted": True}

    def _build(settings, effort=None):
        class _FakeLLM:
            async def ainvoke(self, messages):
                llm_calls.append((effort, messages[1].content))
                return SimpleNamespace(
                    content=(
                        "class Solution:\n"
                        "    def solve(self, nums: List[int]) -> int:\n"
                        "        return len(nums)\n"
                    ),
                    usage_metadata={"input_tokens": 100, "output_tokens": 30, "total_tokens": 130},
                )

        return _FakeLLM()

    settings = Settings(groq_api_key="dummy-key", leetcode_session="s", leetcode_csrftoken="c", dry_run=False)
    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(leetcode_client, "submit_solution", _fake_submit)
    monkeypatch.setattr(agent, "build_llm", _build)
    monkeypatch.setattr("ptod_agent.tools.leetcode.get_settings", lambda: settings)

    token = dry_run_override.set(False)
    try:
        res = await agent.run_potd_agent_async(settings, ["leetcode"])
    finally:
        dry_run_override.reset(token)

    item = res["results"][0]
    assert [c[0] for c in llm_calls] == ["low", "medium"]
    assert "Time limit exceeded" in llm_calls[1][1]
    assert "optimization hint" in llm_calls[1][1].lower()
    assert item["status"] == "Accepted"
    assert item["reasoning_effort"] == "medium"
    assert len(item["attempts"]) == 2
    assert item["usage"] == {"input_tokens": 200, "output_tokens": 60, "total_tokens": 260}


@pytest.mark.anyio
async def test_agent_escalation_stops_on_auth_expired(monkeypatch):
    efforts = []

    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Two Sum",
            "slug": "two-sum",
            "question_id": "1",
            "starter_code": "class Solution:\n    pass\n",
            "statement": "Find two indices.",
        }

    async def _fake_submit(**kwargs):
        return {"platform": "leetcode", "slug": kwargs["slug"], "status": "auth_expired", "submitted": False}

    def _build(settings, effort=None):
        efforts.append(effort)

        class _FakeLLM:
            async def ainvoke(self, messages):
                return SimpleNamespace(content="class Solution:\n    pass\n")

        return _FakeLLM()

    settings = Settings(groq_api_key="dummy-key", leetcode_session="s", leetcode_csrftoken="c", dry_run=False)
    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(leetcode_client, "submit_solution", _fake_submit)
    monkeypatch.setattr(agent, "build_llm", _build)
    monkeypatch.setattr("ptod_agent.tools.leetcode.get_settings", lambda: settings)

    token = dry_run_override.set(False)
    try:
        res = await agent.run_potd_agent_async(settings, ["leetcode"])
    finally:
        dry_run_override.reset(token)

    item = res["results"][0]
    assert efforts == ["low"]
    assert item["status"] == "auth_expired"
    assert len(item["attempts"]) == 1


@pytest.mark.anyio
async def test_agent_escalation_smoke_failure_skips_submit_and_retries(monkeypatch):
    efforts = []
    submit_calls = 0

    async def _lc_fetch(timeout: float = 30.0):
        return {
            "platform": "leetcode",
            "title": "Smoke Case",
            "slug": "smoke-case",
            "question_id": "5",
            "starter_code": "class Solution:\n    def solve(self):\n",
            "statement": "Test smoke escalation.",
        }

    async def _fake_submit(**kwargs):
        nonlocal submit_calls
        submit_calls += 1
        return {"platform": "leetcode", "slug": kwargs["slug"], "status": "Accepted", "submitted": True}

    def _build(settings, effort=None):
        class _FakeLLM:
            async def ainvoke(self, messages):
                efforts.append(effort)
                if effort == "low":
                    return SimpleNamespace(content="raise RuntimeError('bad import')\n")
                return SimpleNamespace(content="class Solution:\n    def solve(self):\n        return 1\n")

        return _FakeLLM()

    settings = Settings(groq_api_key="dummy-key", leetcode_session="s", leetcode_csrftoken="c", dry_run=False)
    monkeypatch.setattr(leetcode_client, "fetch_daily_problem", _lc_fetch)
    monkeypatch.setattr(leetcode_client, "submit_solution", _fake_submit)
    monkeypatch.setattr(agent, "build_llm", _build)
    monkeypatch.setattr("ptod_agent.tools.leetcode.get_settings", lambda: settings)

    token = dry_run_override.set(False)
    try:
        res = await agent.run_potd_agent_async(settings, ["leetcode"])
    finally:
        dry_run_override.reset(token)

    item = res["results"][0]
    assert efforts == ["low", "medium"]
    assert submit_calls == 1
    assert item["status"] == "Accepted"
    assert item["reasoning_effort"] == "medium"
    assert [a["status"] for a in item["attempts"]] == ["smoke_test_failed", "Accepted"]
