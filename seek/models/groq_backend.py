"""Groq (and other OpenAI-compatible providers) via the Chat Completions API.

This is SEEK's free-cloud reasoning path for people without an Anthropic key: Groq's free
tier needs no credit card and hosts strong open-weight models (Llama 3.3 70B, Qwen3 32B,
Kimi K2 ...) at very fast inference speed. The base URL is configurable, so pointing
``groq.base_url`` at another OpenAI-compatible endpoint (OpenRouter, Gemini's OpenAI-compat
endpoint, a self-hosted vLLM server) works too — the API shape is the same.

Like Anthropic's backend, the API key comes from the environment, never from settings.json.
"""
from __future__ import annotations

import json
import os
import uuid

import httpx2 as httpx

from ..config import settings
from .base import Backend, BackendError, TurnResult

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "openai/gpt-oss-120b"


def to_openai(system: str, messages: list[dict]) -> list[dict]:
    """Translate SEEK's canonical Anthropic-shaped blocks to OpenAI chat messages."""
    out: list[dict] = [{"role": "system", "content": system}] if system else []
    for m in messages:
        blocks = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
        if m["role"] == "assistant":
            text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            calls = [{"id": b["id"], "type": "function",
                      "function": {"name": b["name"], "arguments": json.dumps(b.get("input", {}))}}
                     for b in blocks if b.get("type") == "tool_use"]
            msg: dict = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
            continue
        texts = []
        for b in blocks:
            t = b.get("type")
            if t == "text":
                texts.append(b["text"])
            elif t == "image":
                texts.append("[image omitted: this model is text-only]")
            elif t == "tool_result":
                inner = b.get("content", "")
                if isinstance(inner, list):
                    tool_text = "\n".join(x.get("text", "") for x in inner if x.get("type") == "text")
                else:
                    tool_text = str(inner)
                if b.get("is_error"):
                    tool_text = "ERROR: " + tool_text
                out.append({"role": "tool", "tool_call_id": b.get("tool_use_id", ""), "content": tool_text})
        if texts:
            out.append({"role": "user", "content": "\n\n".join(texts)})
    return out


class GroqBackend(Backend):
    name = "groq"
    supports_images = False

    def __init__(self, model: str | None = None, base_url: str | None = None):
        super().__init__(model or settings.get("groq.model", DEFAULT_MODEL))
        self.base_url = (base_url or settings.get("groq.base_url", DEFAULT_BASE_URL)).rstrip("/")

    @property
    def label(self) -> str:
        host = "Groq" if "groq.com" in self.base_url else self.base_url
        return f"{host} ({self.model}), free tier"

    def _api_key(self) -> str | None:
        return os.environ.get("GROQ_API_KEY") or os.environ.get("OPENAI_COMPAT_API_KEY")

    def status(self) -> tuple[bool, str]:
        if self._api_key():
            return True, "credentials found"
        return False, "No GROQ_API_KEY set. Get a free key at console.groq.com, no card needed."

    async def turn(self, system, messages, tools, sink, cancel) -> TurnResult:
        key = self._api_key()
        if not key:
            raise BackendError("No GROQ_API_KEY set. Get a free key at console.groq.com.")
        body = {
            "model": self.model,
            "messages": to_openai(system, messages),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                                 "parameters": t.input_schema}} for t in tools]
        text: list[str] = []
        calls: dict[int, dict] = {}  # index -> {id, name, args_parts}
        usage: dict = {}
        headers = {"Authorization": f"Bearer {key}"}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5)) as c:
                async with c.stream("POST", f"{self.base_url}/chat/completions", json=body, headers=headers) as r:
                    if r.status_code >= 400:
                        body_text = (await r.aread()).decode()[:300]
                        # 429 (rate limit) and 5xx (transient server trouble) are worth retrying —
                        # the agent loop already backs off and retries on retryable=True. A free
                        # tier's rate limit resets quickly, so a flat "Groq error 429" otherwise
                        # surfaces to the user as a hard failure for something that clears itself
                        # within seconds.
                        retryable = r.status_code == 429 or r.status_code >= 500
                        msg = f"Groq error {r.status_code}: {body_text}"
                        if r.status_code == 429:
                            msg = f"Groq free-tier rate limit hit. {body_text}"
                        raise BackendError(msg, retryable=retryable)
                    async for line in r.aiter_lines():
                        if cancel.is_set():
                            return TurnResult([], "cancelled", model=self.model)
                        if not line.startswith("data: "):
                            continue
                        payload = line[len("data: "):].strip()
                        if payload == "[DONE]":
                            break
                        chunk = json.loads(payload)
                        if chunk.get("usage"):
                            usage = {"input_tokens": chunk["usage"].get("prompt_tokens", 0),
                                     "output_tokens": chunk["usage"].get("completion_tokens", 0)}
                        for choice in chunk.get("choices", []):
                            delta = choice.get("delta", {})
                            if delta.get("content"):
                                text.append(delta["content"])
                                sink.text(delta["content"])
                            for tc in delta.get("tool_calls") or []:
                                idx = tc.get("index", 0)
                                slot = calls.setdefault(idx, {"id": tc.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                                                               "name": "", "args": ""})
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["name"] = fn["name"]
                                    sink.tool_start(fn["name"], slot["id"])
                                if fn.get("arguments"):
                                    slot["args"] += fn["arguments"]
        except httpx.ConnectError:
            raise BackendError(f"Could not reach {self.base_url}.", retryable=True)
        content: list[dict] = []
        if text:
            content.append({"type": "text", "text": "".join(text)})
        for slot in calls.values():
            try:
                args = json.loads(slot["args"]) if slot["args"] else {}
            except json.JSONDecodeError:
                args = {"_raw": slot["args"]}
            content.append({"type": "tool_use", "id": slot["id"], "name": slot["name"], "input": args})
        return TurnResult(content, "tool_use" if calls else "end_turn", usage, self.model)
