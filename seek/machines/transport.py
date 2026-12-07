"""Command transports for desktop machines: local subprocess or SSH (asyncssh).

SSH is the secure channel for remote VMs: key-based auth, host-key verification against
known_hosts by default, and no extra ports beyond 22. Passwords, if used, come from the vault.
"""
from __future__ import annotations

import asyncio
import os
import shlex
from dataclasses import dataclass


@dataclass
class CmdResult:
    code: int
    stdout: bytes
    stderr: bytes

    @property
    def text(self) -> str:
        return self.stdout.decode(errors="replace")


class LocalTransport:
    def __init__(self, env: dict | None = None):
        self.env = env or {}

    async def run(self, command: str, stdin: bytes | None = None, timeout: float = 60) -> CmdResult:
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c", command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env={**os.environ, **self.env},
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return CmdResult(124, b"", b"timeout")
        return CmdResult(proc.returncode or 0, out, err)

    async def close(self) -> None:
        pass

    def describe(self) -> str:
        return "local"


class SSHTransport:
    def __init__(self, host: str, port: int = 22, username: str | None = None, key_path: str | None = None,
                 password: str | None = None, known_hosts: str | None = "default", env: dict | None = None):
        self.host, self.port, self.username = host, port, username
        self.key_path, self.password = key_path, password
        self.known_hosts = known_hosts
        self.env = env or {}
        self._conn = None
        self._lock = asyncio.Lock()

    async def _connect(self):
        import asyncssh

        kwargs: dict = {"host": self.host, "port": self.port}
        if self.username:
            kwargs["username"] = self.username
        if self.key_path:
            kwargs["client_keys"] = [os.path.expanduser(self.key_path)]
        if self.password:
            kwargs["password"] = self.password
        if self.known_hosts == "accept-unknown":  # explicit opt-out, shown as a warning in the UI
            kwargs["known_hosts"] = None
        elif self.known_hosts and self.known_hosts != "default":
            kwargs["known_hosts"] = os.path.expanduser(self.known_hosts)
        return await asyncio.wait_for(asyncssh.connect(**kwargs), timeout=20)

    async def run(self, command: str, stdin: bytes | None = None, timeout: float = 60) -> CmdResult:
        async with self._lock:
            if self._conn is None:
                self._conn = await self._connect()
        prefix = " ".join(f"{k}={shlex.quote(v)}" for k, v in self.env.items())
        full = f"export {prefix}; {command}" if prefix else command
        try:
            r = await asyncio.wait_for(
                self._conn.run(f"bash -c {shlex.quote(full)}", input=stdin, encoding=None, check=False), timeout=timeout)
        except (OSError, EOFError, ConnectionError):
            # Dropped connection: reconnect once.
            self._conn = None
            async with self._lock:
                self._conn = await self._connect()
            r = await self._conn.run(f"bash -c {shlex.quote(full)}", input=stdin, encoding=None, check=False)
        except asyncio.TimeoutError:
            return CmdResult(124, b"", b"timeout")
        return CmdResult(r.exit_status if r.exit_status is not None else 1, r.stdout or b"", r.stderr or b"")

    async def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    def describe(self) -> str:
        return f"ssh {self.username + '@' if self.username else ''}{self.host}:{self.port}"
