"""Local open-weight models through Ollama's native /api/chat (tool calling supported).

This is the path to running SEEK on weights you control, including models you fine-tune
yourself (see docs/TRAINING.md): export -> fine-tune -> `ollama create` -> select here.
"""
from __future__ import annotations

import json
import uuid

import httpx2 as httpx

from ..config import settings
from .base import Backend, BackendError, TurnResult


def to_ollama(system: str, messages: list[dict]) -> list[dict]:
    """Translate SEEK's canonical blocks to Ollama chat messages."""
    out: list[dict] = [{"role": "system", "content": system}] if system else []
    names: dict[str, str] = {}
    for m in messages:
        blocks = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
        if m["role"] == "assistant":
            text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            calls = []
            for b in blocks:
                if b.get("type") == "tool_use":
                    names[b["id"]] = b["name"]
                    calls.append({"function": {"name": b["name"], "arguments": b.get("input", {})}})
            msg: dict = {"role": "assistant", "content": text}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
            continue
        texts, images = [], []
        for b in blocks:
            t = b.get("type")
            if t == "text":
                texts.append(b["text"])
            elif t == "image" and b.get("source", {}).get("type") == "base64":
                images.append(b["source"]["data"])
            elif t == "tool_result":
                inner = b.get("content", "")
                if isinstance(inner, list):
                    tool_text = "\n".join(x.get("text", "") for x in inner if x.get("type") == "text")
                    tool_imgs = [x["source"]["data"] for x in inner if x.get("type") == "image" and x.get("source", {}).get("type") == "base64"]
                else:
                    tool_text, tool_imgs = str(inner), []
                if b.get("is_error"):
                    tool_text = "ERROR: " + tool_text
                tm: dict = {"role": "tool", "content": tool_text, "tool_name": names.get(b.get("tool_use_id", ""), "")}
                if tool_imgs:
                    tm["images"] = tool_imgs
                out.append(tm)
        if texts or images:
            um: dict = {"role": "user", "content": "\n\n".join(texts)}
            if images:
                um["images"] = images
            out.append(um)
    return out


def _keep_recent_images(msgs: list[dict], keep: int = 2) -> list[dict]:
    """Small local models have small context windows: send only the most recent screenshots."""
    seen = 0
    for m in reversed(msgs):
        if m.get("images"):
            seen += 1
            if seen > keep:
                m.pop("images")
                m["content"] = (m.get("content") or "") + "\n[earlier image omitted]"
    return msgs


class OllamaBackend(Backend):
    name = "ollama"

    def __init__(self, model: str | None = None, host: str | None = None):
        super().__init__(model or settings.get("ollama.model", "qwen3:8b"))
        self.host = (host or settings.get("ollama.host", "http://127.0.0.1:11434")).rstrip("/")

    @property
    def label(self) -> str:
        return f"Local model ({self.model}) via Ollama"

    def status(self) -> tuple[bool, str]:
        try:
            r = httpx.get(f"{self.host}/api/tags", timeout=2)
            names = [m["name"] for m in r.json().get("models", [])]
            if self.model not in names and f"{self.model}:latest" not in names:
                return False, f"Ollama is running but '{self.model}' is not pulled (`ollama pull {self.model}`)."
            return True, "ready"
        except Exception:
            return False, f"Ollama not reachable at {self.host}."

    async def turn(self, system, messages, tools, sink, cancel) -> TurnResult:
        body = {
            "model": self.model,
            "messages": _keep_recent_images(to_ollama(system, messages)),
            "stream": True,
            "tools": [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                         "parameters": t.input_schema}} for t in tools],
        }
        text, calls, usage = [], [], {}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5)) as c:
                async with c.stream("POST", f"{self.host}/api/chat", json=body) as r:
                    if r.status_code >= 400:
                        raise BackendError(f"Ollama error {r.status_code}: {(await r.aread()).decode()[:300]}")
                    async for line in r.aiter_lines():
                        if cancel.is_set():
                            return TurnResult([], "cancelled", model=self.model)
                        if not line.strip():
                            continue
                        chunk = json.loads(line)
                        msg = chunk.get("message", {})
                        if msg.get("thinking"):
                            sink.thinking(msg["thinking"])
                        if msg.get("content"):
                            text.append(msg["content"])
                            sink.text(msg["content"])
                        for tc in msg.get("tool_calls") or []:
                            fn = tc.get("function", {})
                            args = fn.get("arguments", {})
                            if isinstance(args, str):
                                try:
                                    args = json.loads(args)
                                except json.JSONDecodeError:
                                    args = {"_raw": args}
                            tid = f"toolu_local_{uuid.uuid4().hex[:12]}"
                            calls.append({"type": "tool_use", "id": tid, "name": fn.get("name", ""), "input": args})
                            sink.tool_start(fn.get("name", ""), tid)
                        if chunk.get("done"):
                            usage = {"input_tokens": chunk.get("prompt_eval_count", 0),
                                     "output_tokens": chunk.get("eval_count", 0)}
        except httpx.ConnectError:
            raise BackendError(f"Ollama not reachable at {self.host}. Start it with `ollama serve`.", retryable=True)
        content: list[dict] = []
        if text:
            content.append({"type": "text", "text": "".join(text)})
        content.extend(calls)
        return TurnResult(content, "tool_use" if calls else "end_turn", usage, self.model)
