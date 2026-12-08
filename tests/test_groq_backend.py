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


@app.post("/openai/v1/chat/completions")
async def chat_completions(request: Request):
    auth = request.headers.get("authorization", "")
    body = await request.json()
    CALLS.append({"body": body, "auth": auth})
    if auth != "Bearer test-key":
        return StreamingResponse(iter(['data: {"error":"unauthorized"}\n\n']), media_type="text/event-stream",
                                  status_code=401)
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
