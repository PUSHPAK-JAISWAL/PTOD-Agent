import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ptod_agent import agent
from ptod_agent.config import Settings, get_settings
from ptod_agent.main import app
from ptod_agent.platforms import gfg_client, leetcode_client, tuf_client
from ptod_agent.runtime import compact_text, dry_run_override, extract_python_code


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
