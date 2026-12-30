import asyncio
import json
import subprocess
import sys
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
    send_notification,
)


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
    settings = Settings(
        groq_api_key="test-key-not-real",
        groq_model="openai/gpt-oss-120b",
        llm_reasoning_effort="low",
        llm_max_completion_tokens=1600,
        llm_max_retries=3,
    )
    llm = agent.build_llm(settings)
    assert llm.reasoning_effort == "low"
    assert llm.model_kwargs["include_reasoning"] is False
    assert llm.model_kwargs["max_completion_tokens"] == 1600
    assert llm.reasoning_format is None
    assert llm.max_tokens is None
    assert llm.max_retries == 3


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
    monkeypatch.setattr(agent, "build_llm", lambda settings: _FakeLLM())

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
            "starter_code": "class Solution:\n    pass",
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
    monkeypatch.setattr(agent, "build_llm", lambda settings: _FakeLLM())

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
            "starter_code": "class Solution:\n    pass",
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
    monkeypatch.setattr(agent, "build_llm", lambda settings: _FakeLLM())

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
            "starter_code": "class Solution:\n    pass",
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
    monkeypatch.setattr(agent, "build_llm", lambda settings: _FakeLLM())

    settings = Settings(groq_api_key="dummy-key", dry_run=True)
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
    monkeypatch.setattr(agent, "build_llm", lambda settings: _FakeLLM())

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
    assert (await gfg_client.submit_solution("s", "pass", cookie="", dry_run=False))["status"] == "missing_credentials"
    assert (await gfg_client.submit_solution("s", "pass", cookie="c=1", dry_run=False))["status"] == "not_implemented"
    assert (await tuf_client.submit_solution("s", "pass", cookie="", token="", dry_run=False))[
        "status"
    ] == "missing_credentials"
    assert (await tuf_client.submit_solution("s", "pass", token="tok", dry_run=False))["status"] == "not_implemented"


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
        r'<script>self.__next_f.push([1,"{\"starterCodeByLanguage\":{\"python\":\"class Solution:\\n    def groupAnagrams(self, strs):\\n        pass\"}}"])</script>'
        "</body></html>"
    )

    async def _handler(method, url, kwargs):
        if url == tuf_client.POTD_URL:
            return _text_response(200, listing_html, url=url)
        return _text_response(200, prob_html, url=url)

    monkeypatch.setattr(tuf_client.httpx, "AsyncClient", _fake_async_client_cls(_handler))
    res = await tuf_client.fetch_daily_problem()
    assert res["platform"] == "tuf"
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
    monkeypatch.setattr(agent, "build_llm", lambda s: _FakeLLM())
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
    assert "SECRET_GENERATED_CODE_SHOULD_NOT_LEAK" not in content
    assert "ALSO_HIDDEN" not in content

    async def _fail_handler(method, url, kwargs):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr("ptod_agent.runtime.httpx.AsyncClient", _fake_async_client_cls(_fail_handler))
    assert await send_notification("https://hooks.example.test/abc", results, dry_run=False) is False
