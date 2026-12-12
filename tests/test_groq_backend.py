"""Drives SEEK's Groq backend against a local fake OpenAI-compatible server.

Verifies message translation (text, tool_use, tool_result -> OpenAI chat format), streamed
tool-call argument reassembly, and status() reading GROQ_API_KEY from the environment. Shaped
after the real response chunks observed from api.groq.com/openai/v1 (see groq_backend.py).
"""
import asyncio
import json
import os
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from seek.models.base import BackendError
from seek.models.groq_backend import GroqBackend, to_openai

CALLS: list[dict] = []


def sse(chunks):
    for c in chunks:
        yield f"data: {json.dumps(c)}\n\n"
    yield "data: [DONE]\n\n"


def text_reply(text):
    return [
        {"choices": [{"index": 0, "delta": {"role": "assistant"}}]},
        {"choices": [{"index": 0, "delta": {"content": text}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 3}},
    ]


def tool_call_reply(call_id, name, args_json):
    # Real Groq streams tool-call arguments in fragments, as chars/words arrive from the model.
    half = len(args_json) // 2
    return [
        {"choices": [{"index": 0, "delta": {"role": "assistant"}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": call_id, "function": {"name": name, "arguments": ""}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": args_json[:half]}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": args_json[half:]}}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 15}},
    ]


app = FastAPI()


@app.get("/openai/v1/models")
async def list_models():
    return {"data": [{"id": "accounts/x/models/spare-model", "supports_chat": True, "supports_tools": True},
                     {"id": "accounts/x/models/some-embedding", "supports_chat": True, "supports_tools": False},
                     {"id": "accounts/x/routers/fast-spot", "supports_chat": True, "supports_tools": True}]}


@app.post("/openai/v1/chat/completions")
async def chat_completions(request: Request):
    auth = request.headers.get("authorization", "")
    body = await request.json()
    CALLS.append({"body": body, "auth": auth})
    if auth != "Bearer test-key":
        return StreamingResponse(iter(['data: {"error":"unauthorized"}\n\n']), media_type="text/event-stream",
                                  status_code=401)
    if body.get("model") == "limited-model":
        return StreamingResponse(iter(['data: {"error":{"message":"tpm limit"}}\n\n']), media_type="text/event-stream",
                                  status_code=429, headers={"retry-after": "7"})
    if body.get("model", "").endswith("gone-model") or body.get("model") == "gone-model":
        return StreamingResponse(iter(['{"error":{"message":"The model `gone-model` does not exist","code":"model_not_found"}}']),
                                  media_type="application/json", status_code=404)
    if body.get("model", "").startswith("accounts/") and not body["model"].endswith("spare-model"):
        return StreamingResponse(iter(['{"error":{"message":"not found","code":"NOT_FOUND"}}']),
                                  media_type="application/json", status_code=404)
    last_text = body["messages"][-1].get("content", "")
    if "TRIGGER_429" in last_text:
        return StreamingResponse(iter(['data: {"error":{"message":"rate limit exceeded"}}\n\n']),
                                  media_type="text/event-stream", status_code=429)
    if body.get("tools"):
        chunks = tool_call_reply("call_xyz", "get_weather", json.dumps({"city": "Tokyo"}))
    else:
        chunks = text_reply("OK")
    return StreamingResponse(sse(chunks), media_type="text/event-stream")


@pytest.fixture(scope="module")
def fake_api():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/openai/v1"
    server.should_exit = True


class FakeTool:
    name = "get_weather"
    description = "Get the current weather for a city."
    input_schema = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}


class _Sink:
    def __init__(self):
        self.texts, self.tool_starts = [], []

    def text(self, d):
        self.texts.append(d)

    def thinking(self, d):
        pass

    def tool_start(self, name, tid, server=False):
        self.tool_starts.append((name, tid))

    def server_result(self, *a, **k):
        pass


def test_to_openai_translates_tool_round_trip():
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
        {"role": "assistant", "content": [
            {"type": "text", "text": "checking"},
            {"type": "tool_use", "id": "toolu_1", "name": "run_python", "input": {"code": "print(1)"}},
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "1"}]},
        ]},
    ]
    out = to_openai("sys prompt", messages)
    assert out[0] == {"role": "system", "content": "sys prompt"}
    assert out[1] == {"role": "user", "content": "hi"}
    assert out[2]["tool_calls"][0]["function"] == {"name": "run_python", "arguments": '{"code": "print(1)"}'}
    assert out[3] == {"role": "tool", "tool_call_id": "toolu_1", "content": "1"}


def test_to_openai_marks_tool_errors_and_drops_images():
    messages = [
        {"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "data": "..."}},
            {"type": "tool_result", "tool_use_id": "t1", "content": "boom", "is_error": True},
        ]},
    ]
    out = to_openai("", messages)
    assert out[0] == {"role": "tool", "tool_call_id": "t1", "content": "ERROR: boom"}
    assert any("image omitted" in m.get("content", "") for m in out if m["role"] == "user")


def test_status_reads_groq_api_key_from_env(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_COMPAT_API_KEY", raising=False)
    b = GroqBackend()
    ok, reason = b.status()
    assert ok is False and "GROQ_API_KEY" in reason

    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    ok, reason = b.status()
    assert ok is True


async def test_text_turn(fake_api, monkeypatch):
    CALLS.clear()
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    b = GroqBackend(model="openai/gpt-oss-120b", base_url=fake_api)
    sink = _Sink()
    r = await b.turn("You are terse.", [{"role": "user", "content": [{"type": "text", "text": "Say OK."}]}], [],
                     sink, asyncio.Event())
    assert r.content == [{"type": "text", "text": "OK"}]
    assert r.stop_reason == "end_turn"
    assert r.usage == {"input_tokens": 12, "output_tokens": 3}
    assert sink.texts == ["OK"]
    assert CALLS[0]["body"]["model"] == "openai/gpt-oss-120b"
    assert CALLS[0]["body"]["stream"] is True


async def test_tool_call_turn_reassembles_streamed_arguments(fake_api, monkeypatch):
    CALLS.clear()
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    b = GroqBackend(model="openai/gpt-oss-120b", base_url=fake_api)
    sink = _Sink()
    r = await b.turn("You have tools.", [{"role": "user", "content": [{"type": "text", "text": "weather in Tokyo?"}]}],
                     [FakeTool()], sink, asyncio.Event())
    assert r.stop_reason == "tool_use"
    assert r.content == [{"type": "tool_use", "id": "call_xyz", "name": "get_weather", "input": {"city": "Tokyo"}}]
    assert sink.tool_starts == [("get_weather", "call_xyz")]
    sent_tools = CALLS[0]["body"]["tools"]
    assert sent_tools[0]["function"]["name"] == "get_weather"


async def test_rate_limit_is_marked_retryable(fake_api, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    b = GroqBackend(model="openai/gpt-oss-120b", base_url=fake_api)
    with pytest.raises(BackendError) as exc_info:
        await b.turn("sys", [{"role": "user", "content": [{"type": "text", "text": "TRIGGER_429"}]}], [],
                     _Sink(), asyncio.Event())
    assert exc_info.value.retryable is True
    assert "rate limit" in str(exc_info.value).lower()


async def test_unauthorized_is_not_retryable(fake_api, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "wrong-key")
    b = GroqBackend(model="openai/gpt-oss-120b", base_url=fake_api)
    with pytest.raises(BackendError) as exc_info:
        await b.turn("sys", [{"role": "user", "content": [{"type": "text", "text": "hi"}]}], [],
                     _Sink(), asyncio.Event())
    assert exc_info.value.retryable is False


async def test_missing_api_key_raises_backend_error(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_COMPAT_API_KEY", raising=False)
    b = GroqBackend()
    with pytest.raises(BackendError):
        await b.turn("sys", [{"role": "user", "content": [{"type": "text", "text": "hi"}]}], [], _Sink(), asyncio.Event())


async def test_rate_limited_model_falls_back_to_next(fake_api, monkeypatch):
    from seek.models import groq_backend
    CALLS.clear(); groq_backend._cooldown.clear(); groq_backend._working.clear()
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    b = GroqBackend(model="limited-model", base_url=fake_api)
    b.fallback_models = ["spare-model"]
    r = await b.turn("sys", [{"role": "user", "content": [{"type": "text", "text": "Say OK."}]}], [], _Sink(), asyncio.Event())
    assert r.content == [{"type": "text", "text": "OK"}] and r.model == "spare-model"
    assert [c["body"]["model"] for c in CALLS] == ["limited-model", "spare-model"]
    # the limited model now cools down for the server's retry-after (7s), so it is skipped
    CALLS.clear()
    await b.turn("sys", [{"role": "user", "content": [{"type": "text", "text": "Say OK."}]}], [], _Sink(), asyncio.Event())
    assert [c["body"]["model"] for c in CALLS] == ["spare-model"]
    groq_backend._cooldown.clear(); groq_backend._working.clear()


async def test_all_models_limited_raises_retryable_with_retry_after(fake_api, monkeypatch):
    from seek.models import groq_backend
    groq_backend._cooldown.clear(); groq_backend._working.clear()
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    b = GroqBackend(model="limited-model", base_url=fake_api)
    b.fallback_models = []
    with pytest.raises(BackendError) as e:
        await b.turn("sys", [{"role": "user", "content": [{"type": "text", "text": "hi"}]}], [], _Sink(), asyncio.Event())
    assert e.value.retryable and e.value.retry_after == 7.0
    groq_backend._cooldown.clear(); groq_backend._working.clear()


def test_lean_tools_drop_heavy_ones_but_keep_unknown():
    from seek.models.groq_backend import LEAN_DROP
    assert "desktop_click" in LEAN_DROP and "browser_open" not in LEAN_DROP and "search_web" not in LEAN_DROP


def test_compact_openai_trims_and_keeps_tool_pairs():
    from seek.models.groq_backend import compact_openai
    msgs = [{"role": "system", "content": "sys"}]
    for i in range(6):
        msgs += [{"role": "user", "content": f"q{i} " + "x" * 3000},
                 {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "t", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": f"c{i}", "content": "y" * 9000},
                 {"role": "assistant", "content": f"a{i}"}]
    out = compact_openai(msgs, max_chars=14000)
    assert out[0]["role"] == "system"
    assert out[-1]["content"] == "a5" and out[1]["role"] == "user"
    assert sum(len(m.get("content") or "") for m in out[1:]) <= 14000
    # every tool message follows an assistant message that made the matching call
    for i, m in enumerate(out):
        if m["role"] == "tool":
            assert out[i - 1]["tool_calls"][0]["id"] == m["tool_call_id"]


async def test_unavailable_model_is_skipped_and_remembered(fake_api, monkeypatch):
    from seek.models import groq_backend
    CALLS.clear(); groq_backend._cooldown.clear(); groq_backend._working.clear()
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    b = GroqBackend(model="gone-model", base_url=fake_api)
    b.fallback_models = ["spare-model"]
    msg = [{"role": "user", "content": [{"type": "text", "text": "Say OK."}]}]
    r = await b.turn("sys", msg, [], _Sink(), asyncio.Event())
    assert r.model == "spare-model" and [c["body"]["model"] for c in CALLS] == ["gone-model", "spare-model"]
    CALLS.clear()
    await b.turn("sys", msg, [], _Sink(), asyncio.Event())
    assert [c["body"]["model"] for c in CALLS] == ["spare-model"]  # not retried
    # if every candidate is unavailable the error is clear and not retryable
    groq_backend._cooldown.clear(); groq_backend._working.clear()
    b.fallback_models = []

    async def no_models(self, key):
        return []
    monkeypatch.setattr(GroqBackend, "_discover", no_models)
    with pytest.raises(BackendError) as e:
        await b.turn("sys", msg, [], _Sink(), asyncio.Event())
    assert e.value.retryable is False and "gone-model" in str(e.value)
    groq_backend._cooldown.clear(); groq_backend._working.clear()


def test_fireworks_key_switches_default_groq_to_fireworks(monkeypatch):
    from seek.models.groq_backend import FIREWORKS_BASE_URL, FIREWORKS_MODELS
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw_test")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    b = GroqBackend()
    assert b.base_url == FIREWORKS_BASE_URL and b.model == FIREWORKS_MODELS[0]
    assert b.fallback_models == FIREWORKS_MODELS and b.hosted_free_tier is False
    assert b._api_key() == "fw_test" and "Fireworks" in b.label and "free tier" not in b.label


def test_without_fireworks_key_groq_is_unchanged(monkeypatch):
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
    b = GroqBackend()
    assert "groq.com" in b.base_url and b.hosted_free_tier is True


async def test_discovers_usable_model_when_configured_ones_are_unavailable(fake_api, monkeypatch):
    from seek.models import groq_backend
    CALLS.clear(); groq_backend._cooldown.clear(); groq_backend._working.clear()
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    b = GroqBackend(model="accounts/x/models/old-name", base_url=fake_api)
    b.fallback_models = ["accounts/x/models/also-gone"]
    r = await b.turn("sys", [{"role": "user", "content": [{"type": "text", "text": "Say OK."}]}], [], _Sink(), asyncio.Event())
    assert r.model == "accounts/x/models/spare-model"
    assert [c["body"]["model"] for c in CALLS] == ["accounts/x/models/old-name", "accounts/x/models/also-gone",
                                                    "accounts/x/models/spare-model"]
    CALLS.clear()  # remembered: next turn goes straight to the working model after the (cooling) primary
    await b.turn("sys", [{"role": "user", "content": [{"type": "text", "text": "Say OK."}]}], [], _Sink(), asyncio.Event())
    assert [c["body"]["model"] for c in CALLS] == ["accounts/x/models/spare-model"]
    groq_backend._cooldown.clear(); groq_backend._working.clear()


def test_smart_routing_heuristic_and_user_text_extraction():
    from seek.models.groq_backend import last_user_text, needs_smart_model
    assert not needs_smart_model("hey what's up") and not needs_smart_model("who is Paul Bettany?")
    assert needs_smart_model("help me debug this python function") and needs_smart_model("compare React and Vue")
    assert needs_smart_model("word " * 50)
    msgs = [
        {"role": "user", "content": [{"type": "text", "text": "<context>time</context>"}, {"type": "text", "text": "debug my code"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "t", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]},
    ]
    assert last_user_text(msgs) == "debug my code"   # tool-result turns don't change the decision


async def test_smart_routing_picks_strong_model_first_on_fireworks(monkeypatch):
    from seek.models import groq_backend as g
    CALLS.clear(); g._cooldown.clear(); g._working.clear()
    monkeypatch.setenv("FIREWORKS_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_API_KEY", "other")
    monkeypatch.setattr(g, "SMART_MODEL", "accounts/fireworks/models/kimi-k3")
    b = GroqBackend()  # Fireworks via env, default (unpinned) model
    assert "fireworks.ai" in b.base_url and b.model == g.FIREWORKS_MODELS[0]

    async def fake_once(self, model, *a, **k):
        CALLS.append({"body": {"model": model}})
        return g.TurnResult([{"type": "text", "text": "ok"}], "end_turn", {}, model)
    monkeypatch.setattr(GroqBackend, "_turn_once", fake_once)

    hard = [{"role": "user", "content": [{"type": "text", "text": "please debug my function"}]}]
    easy = [{"role": "user", "content": [{"type": "text", "text": "hi there"}]}]
    r1 = await b.turn("s", hard, [], _Sink(), asyncio.Event())
    r2 = await b.turn("s", easy, [], _Sink(), asyncio.Event())
    assert r1.model == "accounts/fireworks/models/kimi-k3"
    assert r2.model == b.model and r2.model != r1.model


async def test_fireworks_failure_falls_back_to_groq(monkeypatch):
    from seek.models import groq_backend as g
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw")
    monkeypatch.setenv("GROQ_API_KEY", "gsk")
    b = GroqBackend()
    assert "fireworks.ai" in b.base_url and b._backup() is not None and "groq.com" in b._backup().base_url
    seen = []

    async def chain(self, *a, **k):
        seen.append(self.base_url)
        if "fireworks" in self.base_url:
            raise BackendError("fireworks down", retryable=True)
        return g.TurnResult([{"type": "text", "text": "from groq"}], "end_turn", {}, "m")
    monkeypatch.setattr(GroqBackend, "_turn_chain", chain)
    r = await b.turn("s", [{"role": "user", "content": [{"type": "text", "text": "hi"}]}], [], _Sink(), asyncio.Event())
    assert r.content[0]["text"] == "from groq" and len(seen) == 2
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(BackendError):
        await b.turn("s", [{"role": "user", "content": [{"type": "text", "text": "hi"}]}], [], _Sink(), asyncio.Event())
