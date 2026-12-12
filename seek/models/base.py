"""Model backend interface.

SEEK's canonical conversation format is a list of ``{"role", "content": [blocks]}`` where
blocks follow the Anthropic Messages shape (text, image, tool_use, tool_result, thinking ...).
Backends translate to and from their own wire formats, so the agent loop, memory, tools and
UI never depend on a particular provider. Add a backend by subclassing ``Backend`` and
registering it in ``models/__init__.py``.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class TurnResult:
    content: list[dict]
    stop_reason: str  # end_turn | tool_use | max_tokens | pause_turn | refusal | cancelled
    usage: dict = field(default_factory=dict)
    model: str = ""
    refusal: dict | None = None


class StreamSink(Protocol):
    def text(self, delta: str) -> None: ...
    def thinking(self, delta: str) -> None: ...
    def tool_start(self, name: str, tool_id: str, server: bool = False) -> None: ...
    def server_result(self, name: str, summary: str) -> None: ...


class BackendError(RuntimeError):
    """A failure the user should see in plain language (bad credentials, model offline...)."""

    def __init__(self, message: str, retryable: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after  # seconds the provider asked us to wait, if known


class Backend:
    name = "base"
    supports_server_tools = False  # provider-hosted tools (e.g. Anthropic web_search)
    supports_images = True

    def __init__(self, model: str):
        self.model = model

    @property
    def label(self) -> str:
        """Honest description of what is doing the reasoning, shown in the UI."""
        return f"{self.name}:{self.model}"

    def status(self) -> tuple[bool, str]:
        return True, "ready"

    async def turn(self, system: str, messages: list[dict], tools: list, sink: StreamSink,
                   cancel: asyncio.Event) -> TurnResult:
        raise NotImplementedError

    async def complete(self, system: str, prompt: str) -> str:
        """Single-shot helper (titles, eval judging). Default: run a tool-less turn."""

        class _Null:
            def text(self, d): ...
            def thinking(self, d): ...
            def tool_start(self, *a, **k): ...
            def server_result(self, *a, **k): ...

        r = await self.turn(system, [{"role": "user", "content": [{"type": "text", "text": prompt}]}], [], _Null(),
                            asyncio.Event())
        return "".join(b.get("text", "") for b in r.content if b.get("type") == "text")
