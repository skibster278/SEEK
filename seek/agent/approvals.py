"""Human approval for risky and external actions.

Policy (Settings -> approvals.mode):
  ask           - ask for every 'risky' (local code/shell) and 'external' (remote machine) action
  ask_external  - ask only for 'external' actions
  auto          - never ask (machines set to require_approval='always' still ask)
Per machine, require_approval='always' or 'never' overrides the global policy for that machine.
The user can also approve a tool "for the rest of this task".
"""
from __future__ import annotations

import asyncio
import uuid

from ..config import settings
from ..events import bus


class Approvals:
    def __init__(self) -> None:
        self.pending: dict[str, dict] = {}
        self._futures: dict[str, asyncio.Future] = {}
        self.task_grants: dict[str, set[str]] = {}

    def needed(self, task_id: str, tool, args: dict) -> bool:
        if tool.risk == "safe":
            return False
        if tool.name in self.task_grants.get(task_id, set()):
            return False
        mode = settings.get("approvals.mode", "ask")
        if tool.risk == "external":
            from ..machines.manager import machines

            mid = args.get("machine") or "browser"
            m = machines.get(mid)
            override = (m or {}).get("permissions", {}).get("require_approval", "default")
            if override == "always":
                return True
            if override == "never":
                return False
            return mode in ("ask", "ask_external")
        return mode == "ask"  # risky

    async def request(self, task_id: str, tool, args: dict, summary: str) -> tuple[bool, str]:
        aid = uuid.uuid4().hex[:10]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        req = {"id": aid, "task_id": task_id, "tool": tool.name, "risk": tool.risk, "summary": summary,
               "args": {k: (v if len(str(v)) < 2000 else str(v)[:2000] + "…") for k, v in args.items()}}
        self.pending[aid] = req
        self._futures[aid] = fut
        bus.publish("approval.request", task_id, request=req)
        try:
            decision = await asyncio.wait_for(fut, timeout=float(settings.get("approvals.timeout_s", 300)))
        except asyncio.TimeoutError:
            decision = {"approved": False, "note": "No response from the user (timed out)."}
        finally:
            self.pending.pop(aid, None)
            self._futures.pop(aid, None)
        bus.publish("approval.resolved", task_id, id=aid, approved=decision["approved"])
        return decision["approved"], decision.get("note", "")

    def resolve(self, aid: str, approved: bool, scope: str = "once", note: str = "") -> bool:
        fut = self._futures.get(aid)
        req = self.pending.get(aid)
        if not fut or fut.done():
            return False
        if approved and scope == "task" and req:
            self.task_grants.setdefault(req["task_id"], set()).add(req["tool"])
        fut.set_result({"approved": approved, "note": note})
        return True

    def cancel_task(self, task_id: str) -> None:
        for aid, req in list(self.pending.items()):
            if req["task_id"] == task_id:
                self.resolve(aid, False, note="Task was stopped.")


approvals = Approvals()
