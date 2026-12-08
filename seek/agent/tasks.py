"""Task manager: many concurrent tasks, live steering, interruption and sub-tasks."""
from __future__ import annotations

import asyncio
import json
import time
import uuid

from ..config import settings
from ..db import get_db
from ..events import bus
from ..models import BackendError, get_backend
from .approvals import approvals
from .loop import Agent, set_status, task_row


class TaskManager:
    def __init__(self) -> None:
        self.running: dict[str, asyncio.Task] = {}
        self.agents: dict[str, Agent] = {}
        self.pending: dict[str, list[tuple[str, list[dict]]]] = {}
        self._sem: asyncio.Semaphore | None = None

    @property
    def sem(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(int(settings.get("agent.max_parallel_tasks", 4)))
        return self._sem

    # ---- CRUD ------------------------------------------------------------
    def create(self, title: str = "New task", parent_id: str | None = None) -> dict:
        tid = uuid.uuid4().hex[:12]
        now = time.time()
        get_db().execute("INSERT INTO tasks(id, title, status, parent_id, created, updated) VALUES (?,?,?,?,?,?)",
                         (tid, title[:80], "idle", parent_id, now, now))
        task = self.get(tid)
        bus.publish("task.created", tid, task=task)
        return task

    def get(self, tid: str) -> dict | None:
        return task_row(tid)

    def list(self) -> list[dict]:
        rows = get_db().query(  # eval and practice runs are machine-generated: keep them out of the UI list
            "SELECT * FROM tasks WHERE title NOT LIKE '[eval]%' AND title NOT LIKE '[practice]%' "
            "ORDER BY updated DESC LIMIT 200")
        for t in rows:
            t["plan"] = json.loads(t["plan"] or "[]")
            t["usage"] = json.loads(t["usage"] or "{}")
        return rows

    async def delete(self, tid: str) -> None:
        await self.stop(tid)
        db = get_db()
        for child in db.query("SELECT id FROM tasks WHERE parent_id = ?", (tid,)):
            await self.delete(child["id"])
        db.execute("DELETE FROM messages WHERE task_id = ?", (tid,))
        db.execute("DELETE FROM events WHERE task_id = ?", (tid,))
        db.execute("DELETE FROM tasks WHERE id = ?", (tid,))
        bus.publish("task.deleted", tid)

    def rename(self, tid: str, title: str) -> None:
        get_db().execute("UPDATE tasks SET title = ? WHERE id = ?", (title[:80], tid))
        bus.publish("task.updated", tid, task=self.get(tid))

    def rate(self, tid: str, rating: int) -> None:
        get_db().execute("UPDATE tasks SET rating = ? WHERE id = ?", (max(-1, min(1, rating)), tid))
        bus.publish("task.updated", tid, task=self.get(tid))

    # ---- running ---------------------------------------------------------
    async def send(self, tid: str, text: str, images: list[dict] | None = None) -> str:
        """Send a user message. Starts a run, or steers the running one."""
        task = self.get(tid)
        if not task:
            raise KeyError(tid)
        if tid in self.running and not self.running[tid].done():
            agent = self.agents.get(tid)
            if agent is not None and not images:
                agent.inbox.append(text)
            else:
                self.pending.setdefault(tid, []).append((text, images or []))
            bus.publish("notice", tid, level="info", text="Message queued: SEEK will read it after the current step.")
            return "queued"
        if task["title"] in ("New task", "") and text.strip():
            self.rename(tid, text.strip().splitlines()[0][:60])
        self.running[tid] = asyncio.create_task(self._run(tid, text, images or []))
        return "started"

    async def _run(self, tid: str, text: str, images: list[dict]) -> None:
        agent = None
        try:
            async with self.sem:
                agent = Agent(tid, get_backend())
                self.agents[tid] = agent
                while True:
                    await agent.run_turn(text, images)
                    if agent.inbox:
                        text, images = "\n".join(agent.inbox), []
                        agent.inbox = []
                    elif self.pending.get(tid):
                        text, images = self.pending[tid].pop(0)
                    else:
                        break
            set_status(tid, "idle")
        except asyncio.CancelledError:
            if agent:
                agent.repair()
            set_status(tid, "stopped")
            bus.publish("status", tid, state="idle")
            bus.publish("notice", tid, level="info", text="Stopped.")
        except BackendError as e:
            if agent:
                agent.repair()
            set_status(tid, "error")
            bus.publish("status", tid, state="error")
            bus.publish("notice", tid, level="error", text=str(e))
        except Exception as e:  # last-resort guard: keep SEEK alive, report the bug
            if agent:
                agent.repair()
            set_status(tid, "error")
            bus.publish("status", tid, state="error")
            bus.publish("notice", tid, level="error", text=f"Internal error: {type(e).__name__}: {e}")
            import traceback

            traceback.print_exc()
        finally:
            self.running.pop(tid, None)
            self.agents.pop(tid, None)
            self.pending.pop(tid, None)

    async def stop(self, tid: str) -> bool:
        approvals.cancel_task(tid)
        t = self.running.get(tid)
        agent = self.agents.get(tid)
        if agent:
            agent.cancel_event.set()
        if t and not t.done():
            t.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(t), timeout=5)
            except BaseException:
                pass
            return True
        return False

    async def stop_all(self) -> int:
        ids = list(self.running)
        for tid in ids:
            await self.stop(tid)
        return len(ids)

    async def run_subtask(self, parent_id: str, title: str, brief: str, depth: int) -> str:
        child = self.create(f"↳ {title}", parent_id=parent_id)
        agent = Agent(child["id"], get_backend(), depth=depth)
        set_status(child["id"], "running")
        try:
            report = await agent.run_turn(brief, subtask=True)
            set_status(child["id"], "idle")
            return report or "(the sub-agent produced no report)"
        except asyncio.CancelledError:
            agent.repair()
            set_status(child["id"], "stopped")
            raise
        except BackendError as e:
            agent.repair()
            set_status(child["id"], "error")
            return f"Sub-task failed: {e}"


tasks = TaskManager()
