"""Claude via the official Anthropic SDK (streaming, adaptive thinking, server tools, caching)."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import anthropic

from ..config import settings
from .base import Backend, BackendError, TurnResult

# Models that accept server-side refusal fallbacks with the "default" routing form.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
CONTEXT_BETA = "context-management-2025-06-27"
SERVER_TOOLS = [
    {"type": "web_search_20260318", "name": "web_search"},
    {"type": "web_fetch_20260318", "name": "web_fetch"},
]


def _has_credentials() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").exists()


class AnthropicBackend(Backend):
    name = "anthropic"
    supports_server_tools = True

    def __init__(self, model: str | None = None):
        super().__init__(model or settings.get("anthropic.model", "claude-opus-5-5"))
        self._client: anthropic.AsyncAnthropic | None = None

    @property
    def label(self) -> str:
        return f"Claude ({self.model}) via Anthropic API"

    def status(self) -> tuple[bool, str]:
        if _has_credentials():
            return True, "credentials found"
        return False, "No Anthropic credentials found. Run `ant auth login` or set ANTHROPIC_API_KEY."

    @property
    def client(self) -> anthropic.AsyncAnthropic:
        if self._client is None:
            self._client = anthropic.AsyncAnthropic(max_retries=3)
        return self._client

    def _params(self, system: str, messages: list[dict], tools: list) -> dict:
        tool_specs = [{**t.spec(), "eager_input_streaming": True} for t in tools]
        if settings.get("anthropic.server_web_search", True):
            tool_specs += SERVER_TOOLS
        params: dict = {
            "model": self.model,
            "max_tokens": int(settings.get("anthropic.max_tokens", 32000)),
            "system": system,
            "messages": messages,
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": settings.get("anthropic.effort", "high")},
            "cache_control": {"type": "ephemeral"},  # auto-cache the growing conversation prefix
        }
        if tool_specs:
            params["tools"] = tool_specs
        betas = []
        if settings.get("anthropic.fallbacks", True) and self.model in FALLBACK_MODELS:
            betas.append(FALLBACK_BETA)
            params["fallbacks"] = "default"
        if settings.get("anthropic.context_editing", True):
            # Server-side clearing of old tool results (e.g. screenshots) in long sessions.
            # Done by the API, so SEEK's own history stays append-only.
            betas.append(CONTEXT_BETA)
            params["context_management"] = {"edits": [{"type": "clear_tool_uses_20250919"}]}
        if betas:
            params["betas"] = betas
        return params

    async def turn(self, system, messages, tools, sink, cancel) -> TurnResult:
        params = self._params(system, messages, tools)
        json_retries = 0
        while True:
            try:
                return await self._stream(params, sink, cancel)
            except ValueError:
                # The SDK could not parse a streamed tool input at all: re-issue the turn (bounded).
                json_retries += 1
                if json_retries > 2:
                    raise BackendError("The model produced unparseable tool input three times in a row.")
            except anthropic.AuthenticationError:
                raise BackendError("Anthropic rejected the credentials. Run `ant auth login` or set a valid ANTHROPIC_API_KEY.")
            except anthropic.PermissionDeniedError as e:
                raise BackendError(f"Anthropic denied access: {e.message}")
            except anthropic.NotFoundError:
                raise BackendError(f"Model '{self.model}' was not found for this account. Pick another in Settings.")
            except anthropic.BadRequestError as e:
                raise BackendError(f"Anthropic rejected the request: {e.message}")
            except anthropic.RateLimitError:
                raise BackendError("Rate limited by Anthropic (after retries). Wait a moment and say 'continue'.", retryable=True)
            except anthropic.APIStatusError as e:
                raise BackendError(f"Anthropic API error ({e.status_code}): {e.message}", retryable=e.status_code >= 500)
            except anthropic.APIConnectionError:
                raise BackendError("Could not reach the Anthropic API (network).", retryable=True)
            except TypeError as e:
                if "authentication" in str(e).lower():
                    raise BackendError("No Anthropic credentials. Run `ant auth login` (or set ANTHROPIC_API_KEY) and "
                                       "restart SEEK, or switch to a local/offline backend in Settings.")
                raise

    async def _stream(self, params: dict, sink, cancel: asyncio.Event) -> TurnResult:
        async with self.client.beta.messages.stream(**params) as stream:
            async for event in stream:
                if cancel.is_set():
                    return TurnResult([], "cancelled", model=self.model)
                et = event.type
                if et == "text":
                    sink.text(event.text)
                elif et == "content_block_start":
                    cb = event.content_block
                    if cb.type == "tool_use":
                        sink.tool_start(cb.name, cb.id)
                    elif cb.type == "server_tool_use":
                        sink.tool_start(cb.name, cb.id, server=True)
                    elif cb.type.endswith("_tool_result"):
                        sink.server_result(cb.type, _summarize_server_result(cb))
                elif et == "content_block_delta" and getattr(event.delta, "type", "") == "thinking_delta":
                    sink.thinking(event.delta.thinking)
            msg = await stream.get_final_message()
        u = msg.usage
        usage = {
            "input_tokens": u.input_tokens or 0,
            "output_tokens": u.output_tokens or 0,
            "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
        }
        refusal = None
        if msg.stop_reason == "refusal" and getattr(msg, "stop_details", None):
            sd = msg.stop_details
            refusal = {"category": getattr(sd, "category", None), "explanation": getattr(sd, "explanation", None)}
        return TurnResult([b.to_dict() for b in msg.content], msg.stop_reason or "end_turn", usage, msg.model, refusal)


def _summarize_server_result(cb) -> str:
    try:
        content = cb.content
        if isinstance(content, list):
            return f"{len(content)} results: " + "; ".join(getattr(r, "title", "") or getattr(r, "url", "") for r in content[:4])
        if getattr(content, "error_code", None):
            return f"error: {content.error_code}"
        url = getattr(content, "url", "")
        return f"fetched {url}" if url else "done"
    except Exception:
        return "done"
