import asyncio
import json
import textwrap

import pytest

from seek.agent.approvals import approvals
from seek.agent.loop import Agent, load_history
from seek.agent.tasks import tasks
from seek.config import settings
from seek.memory import memory
from seek.models import get_backend
from seek.tools import registry
from seek.tools.base import validate
from seek.vault import vault


def assert_history_valid(history):
    """Every tool_use must be answered by a tool_result in the next message."""
    for i, m in enumerate(history):
        uses = [b["id"] for b in m["content"] if b.get("type") == "tool_use"]
        if uses:
            nxt = history[i + 1]
            got = {b["tool_use_id"] for b in nxt["content"] if b.get("type") == "tool_result"}
            assert set(uses) <= got, f"dangling tool_use at message {i}"


def test_memory_crud_and_recall():
    m = memory.add("The user's dog is named Pixel", "fact", "pets,dog", 3)
    memory.add("Prefers metric units", "preference", "units", 5)
    assert memory.search("what is my dog called")[0]["id"] == m["id"]
    recalled = [r["content"] for r in memory.recall("tell me about pets")]
    assert "Prefers metric units" in recalled  # importance-5 entries are always recalled
    memory.update(m["id"], content="The user's dog is named Byte")
    assert memory.search("dog")[0]["content"].endswith("Byte")
    assert memory.delete(m["id"]) and not memory.get(m["id"])


def test_schema_validation():
    schema = registry.get("update_plan").input_schema
    assert validate(schema, {"steps": [{"title": "a", "status": "done"}]}) == []
    errs = validate(schema, {"steps": [{"title": "a", "status": "bogus"}]})
    assert errs and "must be one of" in errs[0]
    assert validate(schema, {}) == ["input.steps: required"]


def test_plugin_hot_load(tmp_path):
    (tmp_path / "greet.py").write_text(textwrap.dedent('''
        from seek.tools import tool
        @tool("greet", "Say hi", {"properties": {"name": {"type": "string"}}, "required": ["name"]})
        def greet(ctx, name):
            return f"hi {name}"
    '''))
    (tmp_path / "broken.py").write_text("raise RuntimeError('boom')")
    report = registry.load_plugins(tmp_path)
    assert "greet.py" in report["loaded"] and "broken.py" in report["errors"]
    t = registry.get("greet")
    assert t.source == "plugin:greet"
    assert asyncio.run(t.handler(None, name="SEEK")) == "hi SEEK"
    registry.unregister_source("plugin:greet")


def test_vault_never_leaks():
    vault.set("test_pw", "hunter2-very-secret", "test", ["browser"])
    assert vault.get("test_pw") == "hunter2-very-secret"
    assert vault.allowed_on("test_pw", "browser") and not vault.allowed_on("test_pw", "other")
    assert "hunter2" not in vault.scrub("the password is hunter2-very-secret ok")
    assert "hunter2" not in json.dumps(vault.list())
    raw = (vault.path).read_text()
    assert "hunter2" not in raw  # encrypted at rest
    vault.delete("test_pw")


async def test_agent_loop_offline_with_tools():
    t = tasks.create("t")
    agent = Agent(t["id"], get_backend("offline"))
    answer = await agent.run_turn("calculate 6*7")
    assert "42" in answer
    hist = load_history(t["id"])
    assert_history_valid(hist)
    assert any(b.get("name") == "run_python" for m in hist for b in m["content"] if b.get("type") == "tool_use")
    # memory recall is injected as context on the next turn
    await agent.run_turn("remember that the launch codename is BLUEFIN")
    await agent.run_turn("what do you remember about the launch codename")
    first_block = load_history(t["id"])[-4]["content"][0]["text"]
    assert "<context>" in first_block and "BLUEFIN" in first_block


async def test_approval_denied_is_reported_to_model():
    settings.update({"approvals": {"mode": "ask"}})
    t = tasks.create("deny")
    agent = Agent(t["id"], get_backend("offline"))
    run = asyncio.create_task(agent.run_turn("calculate 1+1"))
    for _ in range(100):
        await asyncio.sleep(0.02)
        if approvals.pending:
            break
    (aid, req), = approvals.pending.items()
    assert req["tool"] == "run_python" and req["risk"] == "risky"
    approvals.resolve(aid, False, note="not now")
    await run
    hist = load_history(t["id"])
    res = [b for m in hist for b in m["content"] if b.get("type") == "tool_result"][0]
    assert res["is_error"] and "denied" in json.dumps(res["content"]) and "not now" in json.dumps(res["content"])
    assert_history_valid(hist)


async def test_interrupt_repairs_history():
    t = tasks.create("slow")
    await tasks.send(t["id"], "```python\nimport time; time.sleep(30)\n```")
    for _ in range(200):
        await asyncio.sleep(0.02)
        if any(b.get("type") == "tool_use" for m in load_history(t["id"]) for b in m["content"]):
            break
    assert await tasks.stop(t["id"])
    hist = load_history(t["id"])
    assert tasks.get(t["id"])["status"] == "stopped"
    assert_history_valid(hist)
    assert "Interrupted" in json.dumps(hist[-1]["content"])
    # the task can continue afterwards
    await tasks.send(t["id"], "calculate 2+3")
    for _ in range(200):
        await asyncio.sleep(0.02)
        if t["id"] not in tasks.running:
            break
    assert "5" in json.dumps(load_history(t["id"])[-1]["content"])


async def test_parallel_tasks_and_subtask():
    a, b = tasks.create("a"), tasks.create("b")
    await tasks.send(a["id"], "calculate 10**3")
    await tasks.send(b["id"], "calculate 10**4")
    for _ in range(300):
        await asyncio.sleep(0.02)
        if not tasks.running:
            break
    assert "1000" in json.dumps(load_history(a["id"])) and "10000" in json.dumps(load_history(b["id"]))
    report = await tasks.run_subtask(a["id"], "sub", "calculate 3*3", depth=1)
    assert "9" in report
    assert any(t["parent_id"] == a["id"] for t in tasks.list())


async def test_eval_suite_core_offline():
    from seek.evals.runner import run_suite

    from seek.machines.manager import machines

    res = await run_suite("core", "offline")
    await machines.close_all()
    failed = [c for c in res["cases"] if not c.get("skipped") and not c["passed"]]
    assert not failed, json.dumps(failed, indent=1)[:3000]


def test_training_export():
    from seek.learning.export import export_jsonl

    t = tasks.create("export me")
    asyncio.run(Agent(t["id"], get_backend("offline")).run_turn("calculate 2+2"))
    tasks.rate(t["id"], 1)
    lines = [json.loads(l) for l in export_jsonl(min_rating=1).splitlines()]
    rec = next(l for l in lines if l["id"] == t["id"])
    roles = [m["role"] for m in rec["chat"]]
    assert roles[0] == "system" and "tool" in roles and rec["tools"]
    assert any(m.get("tool_calls") for m in rec["chat"] if m["role"] == "assistant")
