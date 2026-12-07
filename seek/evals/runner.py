"""SEEK evaluation harness.

Suites are JSON files in ``evals/suites``. Each case sends a prompt to a fresh task, then runs
checks against the final answer, the tool calls made, the workspace and memory. Results are
stored in the database (Evals panel) so you can compare backends, prompts and SEEK versions.

Check types:
  contains / not_contains / regex      - on the final answer (case-insensitive)
  tool_called / tool_not_called        - a tool name used during the case
  no_tool_errors                       - every tool call succeeded
  file_exists / file_contains          - workspace files (value: path or [path, text])
  memory_contains                      - long-term memory has an entry containing text
  number                               - the answer contains this number (value, or [value, tolerance]);
                                         thousands separators are ignored
  py_check                             - Python code run in the workspace exits 0 (tests SEEK's files)
  tool_output_contains                 - some tool result contained this text
  max_turns                            - finished within N model turns
  judge                                - an LLM grader applies a rubric (skipped on offline)
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ..agent.approvals import approvals
from ..agent.loop import Agent, load_history
from ..agent.tasks import tasks
from ..config import ROOT, WORKSPACE_DIR, settings
from ..db import get_db
from ..memory import memory
from ..models import Backend, get_backend
from ..tools import registry

SUITES = ROOT / "evals" / "suites"


def _tool_calls(history: list[dict]) -> tuple[list[str], int, int]:
    names, errors, turns = [], 0, 0
    for m in history:
        if m["role"] == "assistant":
            turns += 1
        for b in m["content"]:
            if b.get("type") in ("tool_use", "server_tool_use"):
                names.append(b["name"])
            if b.get("type") == "tool_result" and b.get("is_error"):
                errors += 1
    return names, errors, turns


def _result_text(block: dict) -> str:
    c = block.get("content", "")
    return "\n".join(x.get("text", "") for x in c if x.get("type") == "text") if isinstance(c, list) else str(c)


async def _judge(backend, rubric: str, prompt: str, answer: str) -> tuple[bool, str]:
    verdict = await backend.complete(
        "You grade AI assistant answers strictly against a rubric. Reply with PASS or FAIL on the first line, "
        "then one sentence of justification.",
        f"RUBRIC:\n{rubric}\n\nUSER PROMPT:\n{prompt}\n\nASSISTANT ANSWER:\n{answer}",
    )
    return verdict.strip().upper().startswith("PASS"), verdict.strip()[:300]


_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _has_number(answer: str, value, tol: float = 1e-6) -> bool:
    target = float(value)
    for tok in _NUM.findall(answer):
        try:
            if abs(float(tok.replace(",", "")) - target) <= max(tol, 1e-9):
                return True
        except ValueError:
            continue
    return False


def _py_check(code: str, timeout: int = 60) -> tuple[bool, str]:
    # A private bytecode cache: a stale .pyc from an earlier import of the file under test (same
    # size, same mtime second) would otherwise grade the old code.
    with tempfile.TemporaryDirectory() as cache:
        env = {**os.environ, "PYTHONPYCACHEPREFIX": cache}
        try:
            r = subprocess.run([sys.executable, "-c", code], cwd=WORKSPACE_DIR, capture_output=True, text=True,
                               timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            return False, "check timed out"
    err = (r.stderr.strip().splitlines() or [""])[-1]
    return r.returncode == 0, err[:300]


async def run_case(case: dict, backend_name, title_prefix: str = "[eval]") -> dict:
    """Run one case. ``backend_name`` is a registered backend name, or a Backend instance."""
    backend = backend_name if isinstance(backend_name, Backend) else get_backend(backend_name)
    if case.get("requires") == "llm" and backend.name == "offline":
        return {"id": case["id"], "skipped": True, "reason": "needs a language model backend"}
    for rel, content in case.get("setup_files", {}).items():
        p = WORKSPACE_DIR / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    for rel in case.get("cleanup_files", []):
        (WORKSPACE_DIR / rel).unlink(missing_ok=True)
    task = tasks.create(f"{title_prefix} {case['id']}")
    tid = task["id"]
    approvals.task_grants[tid] = {t.name for t in registry.all()}  # evals run unattended
    agent = Agent(tid, backend)
    t0 = time.time()
    error = None
    try:
        answer = await asyncio.wait_for(agent.run_turn(case["prompt"]), timeout=case.get("timeout", 300))
    except Exception as e:
        answer, error = "", f"{type(e).__name__}: {e}"
    history = load_history(tid)
    names, tool_errors, turns = _tool_calls(history)
    results = []
    for chk in case.get("checks", []):
        typ, val = chk["type"], chk.get("value")
        ok, note = False, ""
        if typ == "contains":
            ok = str(val).lower() in answer.lower()
        elif typ == "not_contains":
            ok = str(val).lower() not in answer.lower()
        elif typ == "regex":
            ok = re.search(val, answer, re.I | re.S) is not None
        elif typ == "tool_called":
            ok = val in names
        elif typ == "tool_not_called":
            ok = val not in names
        elif typ == "no_tool_errors":
            ok = tool_errors == 0
        elif typ == "file_exists":
            ok = (WORKSPACE_DIR / val).exists()
        elif typ == "file_contains":
            p = WORKSPACE_DIR / val[0]
            ok = p.exists() and val[1].lower() in p.read_text(errors="replace").lower()
        elif typ == "memory_contains":
            ok = any(str(val).lower() in m["content"].lower() for m in memory.list())
        elif typ == "number":
            v, tol = (val if isinstance(val, list) else [val, 1e-6])
            ok = _has_number(answer, v, float(tol))
        elif typ == "py_check":
            ok, note = await asyncio.to_thread(_py_check, val)
        elif typ == "tool_output_contains":
            ok = any(str(val) in _result_text(b) for m in history for b in m["content"] if b.get("type") == "tool_result")
        elif typ == "max_turns":
            ok = turns <= int(val)
        elif typ == "judge":
            if backend.name == "offline":
                ok, note = True, "skipped (offline)"
            else:
                ok, note = await _judge(backend, val, case["prompt"], answer)
        results.append({"check": chk, "ok": ok, "note": note})
    approvals.task_grants.pop(tid, None)
    if not case.get("keep_task"):
        await tasks.delete(tid)
    return {
        "id": case["id"], "task_id": None if not case.get("keep_task") else tid, "passed": error is None and all(r["ok"] for r in results), "checks": results,
        "answer": answer[:2000], "tools": names, "tool_errors": tool_errors, "turns": turns,
        "seconds": round(time.time() - t0, 1), "error": error,
    }


async def run_suite(suite: str = "core", backend_name: str | None = None) -> dict:
    path = SUITES / f"{suite}.json"
    if not path.exists():
        raise FileNotFoundError(f"No eval suite '{suite}' in {SUITES}")
    spec = json.loads(path.read_text())
    from ..machines.manager import machines

    machines.seed_defaults()  # evals may run outside the server (CLI)
    backend = get_backend(backend_name)
    cases = []
    for case in spec["cases"]:
        cases.append(await run_case(case, backend_name))
    scored = [c for c in cases if not c.get("skipped")]
    passed = sum(1 for c in scored if c["passed"])
    res = {"suite": suite, "backend": backend.name, "model": backend.model, "passed": passed, "total": len(scored),
           "score": passed / len(scored) if scored else 0.0, "cases": cases}
    get_db().execute(
        "INSERT INTO eval_runs(suite, backend, model, score, passed, total, details, created) VALUES (?,?,?,?,?,?,?,?)",
        (suite, backend.name, backend.model, res["score"], passed, len(scored), json.dumps(cases), time.time()))
    return res


def print_report(res: dict) -> None:
    score = f"{res['passed']}/{res['total']} ({res['score']:.0%})" if res["total"] else "no cases ran"
    print(f"\nSuite {res['suite']} on {res['backend']}:{res['model']}  →  {score}\n")
    for c in res["cases"]:
        if c.get("skipped"):
            print(f"  SKIP {c['id']}: {c['reason']}")
            continue
        print(f"  {'PASS' if c['passed'] else 'FAIL'} {c['id']}  ({c['seconds']}s, {c['turns']} turns, tools: {', '.join(c['tools']) or '-'})")
        if c.get("error"):
            print(f"       error: {c['error']}")
        for r in c["checks"]:
            if not r["ok"]:
                print(f"       ✗ {r['check']}  {r['note']}")
