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
import logging
import os
import re
import time
import uuid

import httpx2 as httpx

from ..config import settings
from .base import Backend, BackendError, TurnResult

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "openai/gpt-oss-20b"

# Fireworks AI (paid, OpenAI-compatible, much higher limits). Opt-in: set FIREWORKS_API_KEY in the
# environment (never in settings.json) and, while groq.base_url is still the default, SEEK talks to
# Fireworks instead. Catalogs churn fast, so model ids are tried in order, any the account can't
# serve (404) are skipped, and if none work SEEK asks the provider's /models list what the key can use.
FIREWORKS_BASE_URL = "https://api.fireworks.ai/inference/v1"
FIREWORKS_MODELS = [  # verified live with tool calls; ordered fastest-first (voice wants instant replies)
    "accounts/fireworks/models/deepseek-v4p1-flash",  # ~0.6-0.9s to first token
    "accounts/fireworks/models/minimax-m3",           # ~0.9s
    "accounts/fireworks/models/glm-5p3-flash",        # ~1.0-1.2s
    "accounts/fireworks/models/kimi-k3",              # smartest, but ~2-2.5s to first token
    "accounts/fireworks/models/glm-5p3",
    "accounts/fireworks/models/qwen3p8-max",
]

# Groq's free tier rate-limits per model (requests AND tokens per minute, ~6-12k TPM), so when one
# model is limited another usually still has room. Tried in order after the selected model.
FALLBACK_MODELS = ["openai/gpt-oss-20b", "llama-3.1-8b-instant", "llama-3.3-70b-versatile", "openai/gpt-oss-120b"]

# Every request re-sends the system prompt + all tool schemas + history, which on a ~8k-tokens/min
# free tier means a single agent step can use most of the minute. The lean set keeps what a
# voice-first assistant needs (browser, search, code, memory, files) and drops the rest (desktop
# control, shells, sub-tasks, screenshots the text-only model can't see) — about 2k tokens saved
# per request. Turn off with groq.lean_tools = false.
LEAN_DROP = {
    "desktop_click", "desktop_drag", "desktop_key", "desktop_screenshot", "desktop_scroll", "desktop_type",
    "machine_shell", "list_machines", "run_shell", "spawn_subtask", "type_secret", "show_visual",
    "browser_screenshot", "browser_key", "browser_back", "memory_delete", "memory_update",
    "edit_file", "list_files",
}

_working: dict[str, str] = {}  # base_url -> a discovered model that last worked
_cooldown: dict[tuple[str, str], float] = {}  # (base_url, model) -> monotonic time it is usable again


class _RateLimited(Exception):
    """This model can't serve the request right now (rate limit) or at all (not available to this
    key/org: `unavailable`). Either way `turn` moves on to the next model."""

    def __init__(self, wait: float, detail: str, unavailable: bool = False):
        super().__init__(detail)
        self.wait, self.detail, self.unavailable = wait, detail, unavailable


def _msg_chars(m: dict) -> int:
    n = len(m.get("content") or "")
    for c in m.get("tool_calls") or []:
        n += len(c["function"]["arguments"]) + len(c["function"]["name"])
    return n


def compact_openai(msgs: list[dict], max_chars: int = 14000, tool_cap: int = 1200) -> list[dict]:
    """Shrink a chat history so each request stays small: clip old tool outputs, then drop the
    oldest turns (whole user turns first, then whole assistant+tool groups) while keeping the
    system prompt, the latest user message, and every tool call paired with its result."""
    msgs = [dict(m) for m in msgs]
    head = [m for m in msgs if m["role"] == "system"]
    body = [m for m in msgs if m["role"] != "system"]
    last_assistant = max((i for i, m in enumerate(body) if m["role"] == "assistant"), default=-1)
    for i, m in enumerate(body):
        if m["role"] == "tool":
            cap = 6000 if i > last_assistant else tool_cap  # the freshest observation gets more room
            c = m.get("content") or ""
            if len(c) > cap:
                m["content"] = c[:cap] + f"\n…[{len(c) - cap} chars trimmed]"
    total = lambda: sum(_msg_chars(m) for m in body)  # noqa: E731
    while total() > max_chars:
        users = [i for i, m in enumerate(body) if m["role"] == "user"]
        if len(users) > 1:  # drop the oldest whole user turn
            body = body[users[1]:]
            continue
        # one long turn: drop the oldest assistant(+tool results) group after the opening user msg
        j = next((i for i, m in enumerate(body) if i > 0 and m["role"] == "assistant"), None)
        if j is None:
            break
        k = j + 1
        while k < len(body) and body[k]["role"] == "tool":
            k += 1
        if k >= len(body):  # that group is the latest one: keep it
            break
        body = body[:j] + body[k:]
    return head + body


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


SMART_MODEL = "accounts/fireworks/models/kimi-k3"  # slower (~2s to first word) but the strongest reasoner here
_HARD = re.compile(
    r"\b(code|coding|program|script|function|bug|debug|algorithm|regex|sql|analy[sz]e|analysis|compare|versus|"
    r"strategy|plan|essay|proof|prove|derive|calculate|equation|research|summari[sz]e|in detail|step by step|"
    r"pros and cons|trade-?offs?|architecture|think (hard|carefully|deeply)|be smart|really think|should i)\b", re.I)


def last_user_text(messages: list[dict]) -> str:
    """The user's actual words for the current request (skips tool results and the <context> block)."""
    for m in reversed(messages):
        if m.get("role") != "user" or not isinstance(m.get("content"), list):
            continue
        texts = [b.get("text", "") for b in m["content"] if b.get("type") == "text"
                 and not b.get("text", "").lstrip().startswith("<context")
                 and not b.get("text", "").startswith("[Tool budget")]
        if texts and not all(b.get("type") == "tool_result" for b in m["content"]):
            return texts[-1]
    return ""


def needs_smart_model(text: str) -> bool:
    """Casual chat and simple facts stay on the fast model; hard or long requests get the strong one."""
    t = (text or "").strip()
    return len(t.split()) > 45 or bool(_HARD.search(t))


class GroqBackend(Backend):
    name = "groq"
    supports_images = False

    def __init__(self, model: str | None = None, base_url: str | None = None):
        configured_url = (base_url or settings.get("groq.base_url", DEFAULT_BASE_URL)).rstrip("/")
        use_fireworks = (not base_url and bool(os.environ.get("FIREWORKS_API_KEY"))
                         and "groq.com" in configured_url)
        self.base_url = FIREWORKS_BASE_URL if use_fireworks else configured_url
        chosen = model or settings.get("groq.model", DEFAULT_MODEL)
        if use_fireworks and not str(chosen).startswith("accounts/"):
            chosen = FIREWORKS_MODELS[0]  # a Groq-style model id means "no Fireworks choice made yet"
        super().__init__(chosen)
        self.fallback_models: list[str] = (
            list(FIREWORKS_MODELS) if "fireworks.ai" in self.base_url
            else list(FALLBACK_MODELS) if "groq.com" in self.base_url else [])
        self.hosted_free_tier = "groq.com" in self.base_url

    @property
    def label(self) -> str:
        if "groq.com" in self.base_url:
            return f"Groq ({self.model}), free tier"
        host = "Fireworks" if "fireworks.ai" in self.base_url else self.base_url
        return f"{host} ({self.model})"

    def _api_key(self) -> str | None:
        if "fireworks.ai" in self.base_url:
            return os.environ.get("FIREWORKS_API_KEY") or os.environ.get("OPENAI_COMPAT_API_KEY")
        return os.environ.get("GROQ_API_KEY") or os.environ.get("OPENAI_COMPAT_API_KEY")

    def status(self) -> tuple[bool, str]:
        if self._api_key():
            return True, "credentials found"
        if "fireworks.ai" in self.base_url:
            return False, "No FIREWORKS_API_KEY set."
        return False, "No GROQ_API_KEY set. Get a free key at console.groq.com, no card needed."

    def _chain(self) -> list[str]:
        models = [self.model] + [m for m in [_working.get(self.base_url), *self.fallback_models] if m and m != self.model]
        models = list(dict.fromkeys(models))
        if len(models) == 1:
            return models
        now = time.monotonic()
        ready = [m for m in models if _cooldown.get((self.base_url, m), 0) <= now]
        if ready:
            return ready
        wait = min(_cooldown[(self.base_url, m)] for m in models) - now
        raise BackendError("Groq free-tier rate limit hit on every model — waiting for one to free up.",
                           retryable=True, retry_after=max(1.0, wait))

    def _backup(self) -> "GroqBackend | None":
        """If Fireworks is the main provider and a Groq key is also configured, Groq is the safety net."""
        if "fireworks.ai" in self.base_url and os.environ.get("GROQ_API_KEY"):
            return GroqBackend(model=DEFAULT_MODEL, base_url=DEFAULT_BASE_URL)
        return None

    async def turn(self, system, messages, tools, sink, cancel) -> TurnResult:
        try:
            return await self._turn_chain(system, messages, tools, sink, cancel)
        except BackendError as e:
            backup = self._backup()
            if backup is None:
                raise
            log.warning("primary provider failed (%s); falling back to Groq", e)
            return await backup._turn_chain(system, messages, tools, sink, cancel)

    async def _turn_chain(self, system, messages, tools, sink, cancel) -> TurnResult:
        key = self._api_key()
        if not key:
            raise BackendError("No GROQ_API_KEY set. Get a free key at console.groq.com.")
        waits, detail, gone = [], "", []
        # Smart routing (Fireworks, model not pinned by the user): fast model by default, the strong
        # one for hard/long requests. Everything else about the chain (fallbacks, cooldowns) is unchanged.
        smart_first = ("fireworks.ai" in self.base_url and self.model == FIREWORKS_MODELS[0]
                       and settings.get("groq.smart_routing", True) and needs_smart_model(last_user_text(messages)))

        async def attempt(model):
            nonlocal detail
            try:
                r = await self._turn_once(model, key, system, messages, tools, sink, cancel)
                if "groq.com" not in self.base_url and model != self.model:
                    _working[self.base_url] = model  # remember what actually works for this key
                return r
            except _RateLimited as rl:  # this model can't serve us right now: try the next one
                _cooldown[(self.base_url, model)] = time.monotonic() + rl.wait
                (gone if rl.unavailable else waits).append(model if rl.unavailable else rl.wait)
                detail = rl.detail
                return None

        tried = set()
        chain = self._chain()
        if smart_first:
            chain = [SMART_MODEL] + [m for m in chain if m != SMART_MODEL]
        for model in chain:
            tried.add(model)
            if (r := await attempt(model)) is not None:
                return r
        if not waits and gone and "groq.com" not in self.base_url:
            # Every configured model was refused as unavailable: ask the provider what this key can
            # actually use (catalogs rename/retire models often) and try those.
            for model in [m for m in await self._discover(key) if m not in tried][:6]:
                if (r := await attempt(model)) is not None:
                    return r
        if not waits:  # nothing was merely rate-limited: every candidate is unavailable to this key
            raise BackendError(f"None of the models are available to this API key ({', '.join(gone)}). "
                               f"Pick another in Settings → model. {detail}")
        raise BackendError(f"Free-tier rate limit hit. {detail}", retryable=True, retry_after=min(waits))

    async def _discover(self, key: str) -> list[str]:
        """Chat+tool-capable model ids the provider says this key can use, best-looking first."""
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.get(f"{self.base_url}/models", headers={"Authorization": f"Bearer {key}"})
                r.raise_for_status()
            items = r.json().get("data", [])
        except Exception:  # noqa: BLE001 - discovery is best-effort
            return []
        skip = ("embed", "rerank", "whisper", "flux", "image", "tts", "/routers/", "spot", "auto", "rune")
        ids = [m["id"] for m in items if isinstance(m, dict) and m.get("id")
               and m.get("supports_chat", True) and m.get("supports_tools", True)
               and not any(s in m["id"].lower() for s in skip)]
        pref = ("kimi", "deepseek", "glm", "minimax", "qwen", "gpt-oss", "llama")
        return sorted(ids, key=lambda i: next((n for n, p in enumerate(pref) if p in i.lower()), len(pref)))

    async def _turn_once(self, model, key, system, messages, tools, sink, cancel) -> TurnResult:
        lean = settings.get("groq.lean_tools", None)
        if lean is None:
            lean = self.hosted_free_tier  # a paid endpoint with real limits gets the full toolset
        if tools and lean:
            tools = [t for t in tools if t.name not in LEAN_DROP]
        body = {
            "model": model,
            "messages": compact_openai(to_openai(system, messages), int(settings.get(
                "groq.history_chars", 14000 if self.hosted_free_tier else 80000))),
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
                        # 429 (rate limit) / 413 (request too big for this model's per-minute token
                        # budget): this model is unusable right now — `turn` moves on to the next
                        # one, honoring retry-after. 5xx is transient server trouble: retryable.
                        if r.status_code in (429, 413):
                            try:
                                wait = float(r.headers.get("retry-after", 20))
                            except ValueError:
                                wait = 20.0
                            raise _RateLimited(min(max(wait, 2.0), 90.0), body_text)
                        # 404 model_not_found (not enabled for this key/org, or retired): skip it, and
                        # don't retry it for an hour.
                        if r.status_code == 404 or "model_not_found" in body_text:
                            raise _RateLimited(3600.0, body_text, unavailable=True)
                        raise BackendError(f"Groq error {r.status_code}: {body_text}", retryable=r.status_code >= 500)
                    async for line in r.aiter_lines():
                        if cancel.is_set():
                            return TurnResult([], "cancelled", model=model)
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
        return TurnResult(content, "tool_use" if calls else "end_turn", usage, model)
