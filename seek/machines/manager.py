"""Registry of machines SEEK may operate, their permissions, sessions and live screen view."""
from __future__ import annotations

import asyncio
import json
import time
import uuid

from ..db import get_db
from ..events import bus
from ..vault import vault
from .browser import BrowserSession
from .desktop import DesktopSession, b64
from .transport import LocalTransport, SSHTransport

DEFAULT_PERMS = {
    "enabled": True,
    "allow_gui": True,        # screenshots, clicks, typing
    "allow_shell": False,     # machine_shell on desktops
    "require_approval": "default",  # default (follow global policy) | always | never
    "allowed_domains": [],    # browsers: empty = any domain
}


class MachineManager:
    def __init__(self) -> None:
        self._sessions: dict[str, BrowserSession | DesktopSession] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._live: dict[str, asyncio.Task] = {}

    # ---- registry --------------------------------------------------------
    def seed_defaults(self) -> None:
        if not get_db().one("SELECT id FROM machines LIMIT 1"):
            self.create("Sandbox Browser", "browser", {"mode": "local", "headless": True},
                        {**DEFAULT_PERMS}, machine_id="browser")

    def create(self, name: str, kind: str, config: dict, permissions: dict | None = None,
               machine_id: str | None = None) -> dict:
        if kind not in ("browser", "desktop"):
            raise ValueError("kind must be 'browser' or 'desktop'")
        mid = machine_id or f"{kind[:3]}-{uuid.uuid4().hex[:6]}"
        perms = {**DEFAULT_PERMS, **(permissions or {})}
        get_db().execute("INSERT INTO machines(id, name, kind, config, permissions, created) VALUES (?,?,?,?,?,?)",
                         (mid, name, kind, json.dumps(config), json.dumps(perms), time.time()))
        return self.get(mid)

    def get(self, mid: str) -> dict | None:
        r = get_db().one("SELECT * FROM machines WHERE id = ?", (mid,))
        if not r:
            return None
        r["config"] = json.loads(r["config"])
        r["permissions"] = json.loads(r["permissions"])
        r["connected"] = mid in self._sessions
        r["live"] = mid in self._live
        return r

    def list(self) -> list[dict]:
        return [self.get(r["id"]) for r in get_db().query("SELECT id FROM machines ORDER BY created")]

    async def update(self, mid: str, name: str | None = None, config: dict | None = None,
                     permissions: dict | None = None) -> dict | None:
        m = self.get(mid)
        if not m:
            return None
        if name:
            get_db().execute("UPDATE machines SET name = ? WHERE id = ?", (name, mid))
        if config is not None:
            get_db().execute("UPDATE machines SET config = ? WHERE id = ?", (json.dumps({**m["config"], **config}), mid))
        if permissions is not None:
            get_db().execute("UPDATE machines SET permissions = ? WHERE id = ?",
                             (json.dumps({**m["permissions"], **permissions}), mid))
        if config is not None or (permissions or {}).get("enabled") is False or "allowed_domains" in (permissions or {}):
            await self.disconnect(mid)  # reconnect with new settings next time
        return self.get(mid)

    async def delete(self, mid: str) -> bool:
        await self.disconnect(mid)
        return get_db().execute("DELETE FROM machines WHERE id = ?", (mid,)).rowcount > 0

    # ---- permissions -----------------------------------------------------
    def check(self, mid: str, capability: str) -> dict:
        m = self.get(mid)
        if not m:
            raise PermissionError(f"Unknown machine '{mid}'. Call list_machines to see what you may use.")
        p = m["permissions"]
        if not p.get("enabled"):
            raise PermissionError(f"Machine '{m['name']}' is disabled by the user.")
        if capability == "shell" and not p.get("allow_shell"):
            raise PermissionError(f"Shell access to '{m['name']}' is not permitted. Ask the user to enable it.")
        if capability == "gui" and not p.get("allow_gui"):
            raise PermissionError(f"GUI control of '{m['name']}' is not permitted.")
        return m

    # ---- sessions --------------------------------------------------------
    def lock(self, mid: str) -> asyncio.Lock:
        return self._locks.setdefault(mid, asyncio.Lock())

    async def session(self, mid: str):
        if mid in self._sessions:
            s = self._sessions[mid]
            if not isinstance(s, BrowserSession) or s.alive():
                return s
            self._sessions.pop(mid, None)  # browser was closed or crashed: relaunch
        m = self.get(mid)
        if not m:
            raise PermissionError(f"Unknown machine '{mid}'")
        cfg = m["config"]
        if m["kind"] == "browser":
            s = BrowserSession(mid, cfg, m["permissions"].get("allowed_domains") or [])
            await s.start()
        else:
            env = {"XAUTHORITY": cfg["xauthority"]} if cfg.get("xauthority") else {}
            if cfg.get("transport", "local") == "ssh":
                pw = vault.get(cfg["password_secret"]) if cfg.get("password_secret") else None
                t = SSHTransport(cfg["host"], int(cfg.get("port", 22)), cfg.get("username"), cfg.get("key_path"),
                                 pw, cfg.get("known_hosts", "default"), env)
            else:
                t = LocalTransport(env)
            s = DesktopSession(t, cfg.get("display", ":0"))
            await s.check()
        self._sessions[mid] = s
        bus.publish("machine.updated", None, machine=self.get(mid))
        return s

    async def disconnect(self, mid: str) -> None:
        task = self._live.pop(mid, None)
        if task:
            task.cancel()
        s = self._sessions.pop(mid, None)
        if s:
            try:
                await s.close()
            except Exception:
                pass
        bus.publish("machine.updated", None, machine=self.get(mid))

    async def close_all(self) -> None:
        for mid in list(self._sessions):
            await self.disconnect(mid)

    async def capture(self, mid: str, task_id: str | None = None, publish: bool = True) -> tuple[bytes, int, int]:
        s = await self.session(mid)
        data, w, h = await s.screenshot()
        if publish:
            extra = {}
            if isinstance(s, BrowserSession) and s.page:
                extra["url"] = s.page.url
            bus.publish("screen", task_id, machine_id=mid, image=b64(data), width=w, height=h, **extra)
        return data, w, h

    # ---- live view -------------------------------------------------------
    def start_live(self, mid: str, fps: float = 1.5) -> None:
        if mid in self._live:
            return

        async def loop():
            try:
                while True:
                    if not self.lock(mid).locked():
                        try:
                            await self.capture(mid)
                        except Exception as e:
                            bus.publish("notice", None, level="warn", text=f"Live view of {mid} failed: {e}")
                            break
                    await asyncio.sleep(1 / fps)
            finally:
                self._live.pop(mid, None)
                bus.publish("machine.updated", None, machine=self.get(mid))

        self._live[mid] = asyncio.create_task(loop())

    def stop_live(self, mid: str) -> None:
        t = self._live.pop(mid, None)
        if t:
            t.cancel()


machines = MachineManager()
