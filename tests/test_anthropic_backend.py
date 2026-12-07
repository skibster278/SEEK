"""Drives SEEK's Claude backend through the real Anthropic SDK against a local fake API.

Verifies the request SEEK sends (adaptive thinking, effort, eager tool streaming, server tools,
caching, betas) and that streamed thinking/tool-use blocks round-trip unchanged.
"""
import asyncio
import json
import socket
import threading
import time

import anthropic
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from seek.agent.loop import Agent, load_history
from seek.agent.tasks import tasks
from seek.memory import memory
from seek.models.anthropic_backend import AnthropicBackend

CALLS: list[dict] = []


def sse(events):
    for e in events:
        yield f"event: {e['type']}\ndata: {json.dumps(e)}\n\n"


def msg_start():
    return {"type": "message_start", "message": {"id": f"msg_{len(CALLS)}", "type": "message", "role": "assistant",
            "model": "claude-opus-5-5", "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 1, "cache_read_input_tokens": 80}}}


def turn_one():
    args = json.dumps({"content": "User likes teal", "kind": "preference", "importance": 4})
    return [
        msg_start(),
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Should save this."}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig-abc"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Saving that."}},
        {"type": "content_block_stop", "index": 1},
        {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "memory_save", "input": {}}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": args[:20]}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": args[20:]}},
        {"type": "content_block_stop", "index": 2},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None}, "usage": {"output_tokens": 40}},
        {"type": "message_stop"},
    ]


def turn_two():
    return [
        msg_start(),
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Done — I'll remember teal."}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 9}},
        {"type": "message_stop"},
    ]


app = FastAPI()


@app.post("/v1/messages")
async def messages(request: Request):
    body = await request.json()
    CALLS.append({"body": body, "headers": dict(request.headers)})
    events = turn_one() if len(CALLS) == 1 else turn_two()
    return StreamingResponse(sse(events), media_type="text/event-stream")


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
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True


async def test_claude_backend_full_loop(fake_api):
    CALLS.clear()
    backend = AnthropicBackend("claude-opus-5-5")
    backend._client = anthropic.AsyncAnthropic(api_key="test-key", base_url=fake_api, max_retries=0)
    t = tasks.create("claude")
    answer = await Agent(t["id"], backend).run_turn("I really like the color teal")
    assert answer.startswith("Done")
    assert any("teal" in m["content"] for m in memory.list())

    first, second = CALLS[0], CALLS[1]
    b = first["body"]
    assert b["model"] == "claude-opus-5-5" and b["stream"] is True
    assert b["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert b["output_config"]["effort"] in ("low", "medium", "high", "xhigh", "max")
    assert b["cache_control"] == {"type": "ephemeral"}
    assert b["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in first["headers"]["anthropic-beta"]
    names = {tool.get("name"): tool for tool in b["tools"]}
    assert names["memory_save"]["eager_input_streaming"] is True
    assert names["web_search"]["type"] == "web_search_20260318"
    assert "search_web" not in names  # provider search replaces the local tool
    assert isinstance(b["system"], str) and "SEEK" in b["system"]

    # Second request: the assistant turn is replayed unchanged (thinking + signature) and the tool result follows.
    msgs = second["body"]["messages"]
    assistant = msgs[1]["content"]
    assert assistant[0]["type"] == "thinking" and assistant[0]["signature"] == "sig-abc"
    assert assistant[2]["type"] == "tool_use" and assistant[2]["input"]["content"] == "User likes teal"
    result = msgs[2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1"
    assert len(load_history(t["id"])) == 4
    usage = tasks.get(t["id"])["usage"]
    assert usage["turns"] == 2 and usage["cache_read_input_tokens"] == 160
