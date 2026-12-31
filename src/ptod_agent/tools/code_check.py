import asyncio
import json
import subprocess
import sys

from langchain_core.tools import tool

from ptod_agent.runtime import check_python_syntax, compact_text

_SMOKE_HARNESS = r"""
import ast, bisect, collections, functools, heapq, itertools, json, math, sys
from collections import Counter, defaultdict, deque
from typing import Any, Dict, List, Optional, Set, Tuple

payload = json.loads(sys.stdin.read())
code = payload["code"]
starter = payload.get("starter_code") or ""

def _extract_expected(src):
    if not src or not src.strip():
        return None, []
    tree = None
    for candidate in (src, src + "\n        pass\n", src + "\n    pass\n"):
        try:
            tree = ast.parse(candidate)
            break
        except SyntaxError:
            tree = None
    if tree is None:
        return None, []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Solution":
            methods = [n.name for n in node.body if isinstance(n, ast.FunctionDef) and n.name != "__init__"]
            return "Solution", methods
    funcs = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
    return None, funcs

ns = {
    "__name__": "__main__",
    "Any": Any,
    "Dict": Dict,
    "List": List,
    "Optional": Optional,
    "Set": Set,
    "Tuple": Tuple,
    "Counter": Counter,
    "defaultdict": defaultdict,
    "deque": deque,
    "bisect": bisect,
    "collections": collections,
    "functools": functools,
    "heapq": heapq,
    "itertools": itertools,
    "math": math,
    "sys": sys,
}

exec(compile(code, "<solution>", "exec"), ns)

kind, names = _extract_expected(starter)
if kind == "Solution":
    if "Solution" not in ns or not isinstance(ns["Solution"], type):
        raise AttributeError("Missing class Solution")
    inst = ns["Solution"]()
    for method in names:
        if not hasattr(inst, method):
            raise AttributeError(f"Solution missing method {method}")
elif "Solution" in ns and isinstance(ns["Solution"], type):
    ns["Solution"]()
elif names:
    for fn in names:
        if fn not in ns:
            raise AttributeError(f"Missing function {fn}")
"""


@tool
async def validate_python_code(code: str) -> str:
    """Validate Python code syntax using ast.parse without executing it."""
    ok, error = check_python_syntax(code)
    return json.dumps({"ok": ok, "error": error})


@tool
async def run_python_smoke_test(code: str, starter_code: str = "", timeout_seconds: float = 2.0) -> str:
    """Execute candidate Python code in an isolated subprocess to verify import and Solution instantiation."""
    timeout = max(0.5, min(float(timeout_seconds), 10.0))
    payload = json.dumps({"code": code, "starter_code": starter_code})

    def _run() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", "-c", _SMOKE_HARNESS],
            input=payload,
            capture_output=True,
            text=True,
            env={},
            timeout=timeout,
            check=False,
        )

    try:
        proc = await asyncio.to_thread(_run)
    except subprocess.TimeoutExpired:
        return json.dumps({"ok": False, "error": "Local smoke test timed out"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": compact_text(str(exc), 300)})

    if proc.returncode != 0:
        err = compact_text(proc.stderr or proc.stdout or f"exit code {proc.returncode}", 300)
        return json.dumps({"ok": False, "error": err})
    return json.dumps({"ok": True, "error": ""})
