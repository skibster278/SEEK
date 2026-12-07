"""SEEK's tool system.

A tool is a plain async Python function plus a JSON schema and a risk level. Tools are
registered with the ``@tool`` decorator, either in ``seek/tools/*`` (built-ins) or in
``plugins/*.py`` (hot-reloadable without restarting SEEK).

Risk levels drive the approval policy:
  safe      - read-only or sandboxed to SEEK's own state (plan, memory, search)
  risky     - can change the local machine (run code, shell, write files outside workspace)
  external  - acts on a remote machine, browser session or account
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

RISK_LEVELS = ("safe", "risky", "external")


@dataclass
class ToolResult:
    """What a tool returns. ``content`` is text or a list of content blocks (text/image)."""

    content: str | list[dict]
    is_error: bool = False
    display: dict | None = None  # optional extra payload for the UI (e.g. a screenshot)

    def as_blocks(self) -> list[dict]:
        if isinstance(self.content, str):
            return [{"type": "text", "text": self.content or "(no output)"}]
        return self.content

    def preview(self, n: int = 600) -> str:
        if isinstance(self.content, str):
            return self.content[:n]
        parts = []
        for b in self.content:
            if b.get("type") == "text":
                parts.append(b["text"])
            elif b.get("type") == "image":
                parts.append("[image]")
        return "\n".join(parts)[:n]


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Callable[..., Awaitable[Any]]
    risk: str = "safe"
    category: str = "general"
    source: str = "builtin"
    enabled: bool = True
    # Optional: returns a short human summary for approval prompts / activity feed.
    summarize: Callable[[dict], str] | None = None

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}

    def describe_call(self, args: dict) -> str:
        if self.summarize:
            try:
                return self.summarize(args)
            except Exception:
                pass
        short = ", ".join(f"{k}={str(v)[:60]!s}" for k, v in args.items())
        return f"{self.name}({short})"


@dataclass
class ToolContext:
    """Everything a running tool may need. Passed as the first argument to every handler."""

    task_id: str
    depth: int = 0
    agent: Any = None  # the running Agent (for subtasks)
    extras: dict = field(default_factory=dict)

    def emit(self, type_: str, **data: Any) -> None:
        from ..events import bus

        bus.publish(type_, self.task_id, **data)

    @property
    def cancelled(self) -> bool:
        return bool(self.agent and self.agent.cancel_event.is_set())


# ---------------------------------------------------------------------------
# Minimal JSON-schema validation. Inputs come from a model (and, with eager input
# streaming, from a tolerant parser), so every call is validated before it runs.
# ---------------------------------------------------------------------------
_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def validate(schema: dict, value: Any, path: str = "input") -> list[str]:
    errors: list[str] = []
    t = schema.get("type")
    if t:
        py = _TYPES.get(t)
        ok = isinstance(value, py) if py else True
        if t in ("integer", "number") and isinstance(value, bool):
            ok = False
        if t == "integer" and isinstance(value, float) and value.is_integer():
            ok = True
        if not ok:
            return [f"{path}: expected {t}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: must be one of {schema['enum']}")
    if t == "object" and isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}.{req}: required")
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                errors.extend(validate(props[k], v, f"{path}.{k}"))
    if t == "array" and isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            errors.extend(validate(schema["items"], item, f"{path}[{i}]"))
    return errors


def coerce(schema: dict, args: dict) -> dict:
    """Light, lossless coercions (e.g. 3.0 -> 3 for integer fields)."""
    props = schema.get("properties", {})
    out = dict(args)
    for k, v in args.items():
        if props.get(k, {}).get("type") == "integer" and isinstance(v, float) and v.is_integer():
            out[k] = int(v)
    return out


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self.plugin_errors: dict[str, str] = {}

    def register(self, t: Tool) -> Tool:
        self._tools[t.name] = t
        return t

    def unregister_source(self, source: str) -> None:
        for name in [n for n, t in self._tools.items() if t.source == source]:
            del self._tools[name]

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return sorted(self._tools.values(), key=lambda t: (t.category, t.name))

    def active(self, exclude: set[str] | None = None) -> list[Tool]:
        exclude = exclude or set()
        # Deterministic order keeps the prompt-cache prefix stable.
        return [t for t in self.all() if t.enabled and t.name not in exclude]

    def set_enabled(self, name: str, enabled: bool) -> bool:
        t = self._tools.get(name)
        if not t:
            return False
        t.enabled = enabled
        return True

    # ---- plugins ---------------------------------------------------------
    def load_plugins(self, directory: Path) -> dict:
        """(Re)load every ``*.py`` in the plugin directory. Returns a report."""
        directory.mkdir(parents=True, exist_ok=True)
        loaded, self.plugin_errors = [], {}
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            source = f"plugin:{path.stem}"
            self.unregister_source(source)
            mod_name = f"seek_plugin_{path.stem}"
            try:
                spec = importlib.util.spec_from_file_location(mod_name, path)
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                _CURRENT_SOURCE.append(source)
                try:
                    spec.loader.exec_module(mod)  # type: ignore[union-attr]
                finally:
                    _CURRENT_SOURCE.pop()
                loaded.append(path.name)
            except Exception:
                self.plugin_errors[path.name] = traceback.format_exc(limit=3)
        return {"loaded": loaded, "errors": self.plugin_errors}


registry = ToolRegistry()
_CURRENT_SOURCE: list[str] = []


def tool(
    name: str,
    description: str,
    schema: dict | None = None,
    risk: str = "safe",
    category: str = "general",
    summarize: Callable[[dict], str] | None = None,
):
    """Register an async function as a SEEK tool.

    The handler signature is ``async def fn(ctx: ToolContext, **args) -> str | dict | ToolResult``.
    """
    assert risk in RISK_LEVELS, risk
    schema = schema or {"type": "object", "properties": {}}
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})

    def deco(fn: Callable[..., Awaitable[Any]]):
        if not inspect.iscoroutinefunction(fn):
            sync_fn = fn

            async def fn(ctx, **kw):  # type: ignore[no-redef]
                return await asyncio.to_thread(sync_fn, ctx, **kw)

        source = _CURRENT_SOURCE[-1] if _CURRENT_SOURCE else "builtin"
        registry.register(Tool(name, description.strip(), schema, fn, risk, category, source, True, summarize))
        return fn

    return deco
