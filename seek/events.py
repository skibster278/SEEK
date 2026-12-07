"""In-process event bus. Everything SEEK does is published here and fanned out to the UI.

Event types (``type`` field):
  task.created / task.updated / task.deleted
  message           - a user or assistant message was appended
  token             - streaming text delta from the model
  thinking          - streaming reasoning summary delta
  tool.start / tool.end
  plan              - the agent published or updated its plan
  approval.request / approval.resolved
  screen            - a new screenshot from a browser or desktop (base64 JPEG/PNG)
  visual            - a chart / table / document the agent wants displayed
  status            - core state for the 3D intelligence (idle|thinking|acting|speaking|error)
  notice            - info / warning for the user
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from .db import get_db

# Event types worth persisting for replay when a task is reopened.
PERSIST = {"message", "tool.start", "tool.end", "plan", "approval.request", "approval.resolved", "visual", "notice"}


class EventBus:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()
        # Fire-and-forget callbacks (e.g. push.py's approval notifier), run after fan-out.
        # Each should schedule its own async work and never raise; publish() never awaits them.
        self.on_event: list = []

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, type_: str, task_id: str | None = None, **data: Any) -> dict:
        event = {"type": type_, "task_id": task_id, "ts": time.time(), **data}
        if type_ in PERSIST:
            try:
                event["id"] = get_db().log_event(task_id, type_, data)
            except Exception:
                pass
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # A slow client: drop its oldest event rather than block the agent.
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:
                    pass
        for cb in self.on_event:
            try:
                cb(event)
            except Exception:
                pass
        return event


bus = EventBus()
