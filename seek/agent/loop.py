"""SEEK's agent loop: think -> act -> observe -> repeat, with approvals, recovery and live events."""
from __future__ import annotations

import asyncio
import json
import time
from collections import Counter

from ..config import settings
from ..db import get_db
from ..events import bus
from ..memory import memory
from ..models import Backend, BackendError, TurnResult
from ..tools import ToolContext, ToolResult, registry
from ..tools.base import coerce, validate
from ..vault import vault
from .approvals import approvals
from .prompts import SUBTASK_PREFIX, build_system_prompt, context_block

INTERRUPTED = "Interrupted by the user before this action completed."


class Sink:
    """Forwards streaming output from the backend to the UI."""

    def __init__(self, task_id: str):
        self.task_id = task_id
        self.streamed = False

    def text(self, delta: str) -> None:
        self.streamed = True
        bus.publish("token", self.task_id, text=delta)

    def thinking(self, delta: str) -> None:
        bus.publish("thinking", self.task_id, text=delta)

    def tool_start(self, name: str, tool_id: str, server: bool = False) -> None:
        if server:  # provider-hosted tools (web_search/web_fetch) run remotely; show them in the feed
            bus.publish("tool.start", self.task_id, id=tool_id, name=name, summary=f"{name} (server)", risk="safe",
                        server=True)
        bus.publish("status", self.task_id, state="acting" if server else "thinking")

    def server_result(self, name: str, summary: str) -> None:
        bus.publish("tool.end", self.task_id, id=None, name=name, ok="error" not in summary, preview=summary, server=True)


QUICK_STOP = ("[Tool budget used up.] Do not call any more tools. Answer the user NOW, in one or two short "
              "sentences, using what you found. If you found a likely match, say it (and how sure you are); "
              "if you found nothing, say so plainly. Do not apologize at length or list what you tried.")


def load_history(task_id: str) -> list[dict]:
    rows = get_db().query("SELECT role, content FROM messages WHERE task_id = ? ORDER BY id", (task_id,))
    return [{"role": r["role"], "content": json.loads(r["content"])} for r in rows]


def task_row(task_id: str) -> dict | None:
    t = get_db().one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if t:
        t["plan"] = json.loads(t["plan"] or "[]")
        t["usage"] = json.loads(t["usage"] or "{}")
    return t


def set_status(task_id: str, status: str) -> None:
    get_db().execute("UPDATE tasks SET status = ?, updated = ? WHERE id = ?", (status, time.time(), task_id))
    bus.publish("task.updated", task_id, task=task_row(task_id))


class Agent:
    def __init__(self, task_id: str, backend: Backend, depth: int = 0):
        self.task_id = task_id
        self.backend = backend
        self.depth = depth
        self.cancel_event = asyncio.Event()
        self.history = load_history(task_id)
        self.failures: Counter = Counter()
        self.inbox: list[str] = []  # user messages sent while running (live steering)
        self.usage: Counter = Counter()

    # ---- history ---------------------------------------------------------
    def _append(self, role: str, content: list[dict], model: str = "") -> None:
        """Append-only: past turns are never edited (keeps thinking blocks and caches valid)."""
        self.history.append({"role": role, "content": content})
        get_db().execute("INSERT INTO messages(task_id, role, content, model, created) VALUES (?,?,?,?,?)",
                         (self.task_id, role, json.dumps(content), model, time.time()))

    def repair(self) -> None:
        """After an interruption, answer any tool calls left dangling so the history stays valid."""
        if not self.history or self.history[-1]["role"] != "assistant":
            return
        pending = [b for b in self.history[-1]["content"] if b.get("type") == "tool_use"]
        if pending:
            self._append("user", [{"type": "tool_result", "tool_use_id": b["id"], "content": INTERRUPTED, "is_error": True}
                                  for b in pending])

    # ---- main loop -------------------------------------------------------
    async def run_turn(self, user_text: str, images: list[dict] | None = None, subtask: bool = False) -> str:
        k = int(settings.get("agent.auto_recall_memories", 6))
        recalled = memory.recall(user_text, k) if k else []
        from ..machines.manager import machines

        ctx = context_block(recalled, machines.list(), self.backend.label)
        text = (SUBTASK_PREFIX + user_text) if subtask else user_text
        self._append("user", [{"type": "text", "text": ctx}, *(images or []), {"type": "text", "text": text}])
        bus.publish("message", self.task_id, role="user", text=user_text,
                    memories=[{"id": m["id"], "content": m["content"]} for m in recalled])

        final_text = ""
        max_steps = int(settings.get("agent.max_steps", 40))
        tools = self._tools()
        # Voice-first ("minimal") mode: a spoken question must never turn into a long tool crawl. After
        # a few tool rounds or ~40s the model loses its tools and has to answer with what it has.
        quick = bool(settings.get("ui.minimal", False)) and not subtask
        soft_steps = int(settings.get("agent.quick_steps", 4))
        soft_secs = float(settings.get("agent.quick_seconds", 40))
        started = time.monotonic()

        def out_of_budget(step: int) -> bool:
            return quick and (step >= soft_steps or time.monotonic() - started > soft_secs)

        for step in range(max_steps):
            set_status(self.task_id, "running")
            bus.publish("status", self.task_id, state="thinking")
            result = await self._call_backend([] if out_of_budget(step) else tools)
            if result.stop_reason == "cancelled":
                raise asyncio.CancelledError()
            self._append("assistant", result.content, result.model)
            self._account(result)
            text_out = "".join(b.get("text", "") for b in result.content if b.get("type") == "text").strip()
            if text_out:
                final_text = text_out
                bus.publish("message", self.task_id, role="assistant", text=text_out, model=result.model)
            if result.stop_reason == "pause_turn":
                continue
            if result.stop_reason == "refusal":
                r = result.refusal or {}
                bus.publish("notice", self.task_id, level="warn",
                            text=f"The model backend declined this request (category: {r.get('category') or 'unspecified'}). "
                                 "This is the provider's policy, not a SEEK rule. Rephrase, or switch backend in Settings.")
                final_text = final_text or "The model backend declined this request."
                break
            tool_uses = [b for b in result.content if b.get("type") == "tool_use"]
            if not tool_uses and not self.inbox:
                break
            if result.stop_reason == "max_tokens" and tool_uses:
                results = [{"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
                            "content": "Output limit reached while writing this call; the input was truncated and not run. "
                                       "Retry with a smaller input (e.g. write the file in parts)."} for b in tool_uses]
            else:
                results = list(await asyncio.gather(*(self._exec(b) for b in tool_uses)))
            if self.inbox:  # live steering: deliver interjections with the next observation
                msgs, self.inbox = self.inbox, []
                results.append({"type": "text", "text": "Message from the user while you were working:\n" + "\n".join(msgs)})
                for m in msgs:
                    bus.publish("message", self.task_id, role="user", text=m, interjection=True)
            if out_of_budget(step + 1):
                results.append({"type": "text", "text": QUICK_STOP})
            self._append("user", results)
        else:
            bus.publish("notice", self.task_id, level="warn",
                        text=f"Reached the step limit ({max_steps}). Say 'continue' to keep going.")
        bus.publish("status", self.task_id, state="idle")
        return final_text

    def _tools(self) -> list:
        exclude: set[str] = set()
        if self.backend.supports_server_tools and settings.get("anthropic.server_web_search", True):
            exclude |= {"search_web"}  # provider web_search replaces the local one
        if self.depth >= int(settings.get("agent.subtask_depth", 2)):
            exclude.add("spawn_subtask")
        return registry.active(exclude)

    async def _call_backend(self, tools) -> TurnResult:
        delay = 2.0
        for attempt in range(4):
            try:
                return await self.backend.turn(build_system_prompt(), self.history, tools, Sink(self.task_id), self.cancel_event)
            except BackendError as e:
                if not e.retryable or attempt == 3:
                    raise
                wait = min(max(delay, e.retry_after or 0), 25)
                bus.publish("notice", self.task_id, level="warn", text=f"{e} Retrying in {wait:.0f}s…")
                await asyncio.sleep(wait)
                delay *= 2
        raise BackendError("unreachable")

    def _account(self, r: TurnResult) -> None:
        self.usage.update({k: v for k, v in r.usage.items() if isinstance(v, (int, float))})
        db = get_db()
        row = db.one("SELECT usage FROM tasks WHERE id = ?", (self.task_id,))
        total = Counter(json.loads(row["usage"] or "{}")) if row else Counter()
        total.update({k: v for k, v in r.usage.items() if isinstance(v, (int, float))})
        total["turns"] += 1
        db.execute("UPDATE tasks SET usage = ?, backend = ? WHERE id = ?",
                   (json.dumps(total), self.backend.label, self.task_id))
        bus.publish("usage", self.task_id, usage=dict(total), model=r.model)

    # ---- tool execution --------------------------------------------------
    async def _exec(self, block: dict) -> dict:
        tid, name, args = block["id"], block["name"], block.get("input") or {}
        tool = registry.get(name)

        def result(res: ToolResult) -> dict:
            out = {"type": "tool_result", "tool_use_id": tid, "content": res.as_blocks()}
            if res.is_error:
                out["is_error"] = True
            return out

        if not tool or not tool.enabled:
            return result(ToolResult(f"Unknown or disabled tool '{name}'.", is_error=True))
        if not isinstance(args, dict):
            return result(ToolResult("INVALID_JSON: tool input must be an object.", is_error=True))
        errors = validate(tool.input_schema, args)
        if errors:
            return result(ToolResult("INVALID_INPUT: " + "; ".join(errors[:5]), is_error=True))
        args = coerce(tool.input_schema, args)
        summary = tool.describe_call(args)
        t0 = time.time()
        bus.publish("tool.start", self.task_id, id=tid, name=name, summary=summary, risk=tool.risk,
                    args=json.loads(json.dumps(args, default=str)[:3000]) if len(json.dumps(args, default=str)) < 3000 else {})

        if approvals.needed(self.task_id, tool, args):
            set_status(self.task_id, "waiting")
            bus.publish("status", self.task_id, state="waiting")
            ok, note = await approvals.request(self.task_id, tool, args, summary)
            set_status(self.task_id, "running")
            if not ok:
                get_db().audit(self.task_id, name, args, "denied", note)
                bus.publish("tool.end", self.task_id, id=tid, name=name, ok=False, preview="Denied by user", ms=0)
                return result(ToolResult("The user denied this action." + (f" Their note: {note}" if note else "")
                                         + " Do not retry it; adjust your approach or ask.", is_error=True))

        bus.publish("status", self.task_id, state="acting")
        ctx = ToolContext(task_id=self.task_id, depth=self.depth, agent=self)
        try:
            raw = await tool.handler(ctx, **args)
            res = raw if isinstance(raw, ToolResult) else ToolResult(
                raw if isinstance(raw, str) else json.dumps(raw, indent=1, default=str))
        except asyncio.CancelledError:
            get_db().audit(self.task_id, name, args, "interrupted")
            raise
        except PermissionError as e:
            res = ToolResult(f"Not permitted: {e}", is_error=True)
        except TypeError as e:
            res = ToolResult(f"Bad arguments for {name}: {e}", is_error=True)
        except Exception as e:  # recover: report the failure to the model, never crash the task
            res = ToolResult(f"{type(e).__name__}: {e}", is_error=True)

        # Never let a credential leak into the transcript or the UI.
        for b in res.as_blocks():
            if b.get("type") == "text":
                b["text"] = vault.scrub(b["text"])
        if res.is_error:
            self.failures[name] += 1
            if self.failures[name] >= 3:
                res = ToolResult(res.as_blocks() + [{"type": "text", "text":
                    f"[SEEK] {name} has now failed {self.failures[name]} times in this task. Stop retrying it the same "
                    "way: change approach, use a different tool, or report the blocker."}], is_error=True)
        else:
            self.failures[name] = 0
        ms = int((time.time() - t0) * 1000)
        get_db().audit(self.task_id, name, args, "error" if res.is_error else "ok", res.preview(500))
        bus.publish("tool.end", self.task_id, id=tid, name=name, ok=not res.is_error, preview=res.preview(700), ms=ms)
        return result(res)
