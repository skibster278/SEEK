"""Code execution: Python and shell, run in SEEK's workspace directory.

This is real execution on the host running SEEK (it is how SEEK builds, tests and analyzes).
It is *not* a security sandbox: both tools are 'risky' and go through the approval policy.
For isolation, run SEEK itself inside a container or VM (see docs/MACHINES.md).
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

from ..config import WORKSPACE_DIR, settings
from .base import ToolContext, ToolResult, tool

MAX_OUT = 20000


def _snapshot(root: Path) -> dict[str, float]:
    out = {}
    for p in root.rglob("*"):
        if p.is_file() and ".seek_exec" not in p.parts:
            try:
                out[str(p.relative_to(root))] = p.stat().st_mtime
            except OSError:
                pass
        if len(out) > 5000:
            break
    return out


async def _run(ctx: ToolContext, argv: list[str], timeout: int, stdin: bytes | None = None) -> ToolResult:
    before = _snapshot(WORKSPACE_DIR)
    t0 = time.time()
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(WORKSPACE_DIR), stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "PYTHONUNBUFFERED": "1", "MPLBACKEND": "Agg",
             "PYTHONDONTWRITEBYTECODE": "1"},  # stale .pyc files could mask same-second edits
        start_new_session=True,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
        timed_out = False
    except (asyncio.TimeoutError, asyncio.CancelledError) as e:
        try:
            os.killpg(proc.pid, 9)
        except Exception:
            proc.kill()
        out, err = b"", b""
        if isinstance(e, asyncio.CancelledError):
            raise
        timed_out = True
    dt = time.time() - t0
    after = _snapshot(WORKSPACE_DIR)
    changed = sorted(k for k, v in after.items() if before.get(k) != v)
    o = out.decode(errors="replace")
    e = err.decode(errors="replace")
    parts = [f"exit code: {'TIMEOUT' if timed_out else proc.returncode}  ({dt:.1f}s)"]
    if o:
        parts.append("stdout:\n" + (o if len(o) < MAX_OUT else o[:MAX_OUT // 2] + "\n...[truncated]...\n" + o[-MAX_OUT // 2:]))
    if e:
        parts.append("stderr:\n" + e[-MAX_OUT // 2:])
    if changed:
        parts.append("files created/modified in workspace: " + ", ".join(changed[:50]))
    images = [c for c in changed if c.lower().endswith((".png", ".jpg", ".jpeg", ".svg"))]
    if images:
        ctx.emit("files", paths=images)
    failed = timed_out or proc.returncode != 0
    return ToolResult("\n\n".join(parts), is_error=failed)


@tool(
    "run_python",
    """Run a Python 3 script in the workspace directory and return stdout/stderr/exit code.
Use for calculations, data analysis (pandas/numpy if installed), file processing, plotting
(save figures to files; matplotlib uses the Agg backend), and to *verify* your own work.
State persists only through files. Default timeout 120s.""",
    {"properties": {"code": {"type": "string"}, "timeout": {"type": "integer"}}, "required": ["code"]},
    risk="risky",
    category="code",
    summarize=lambda a: "python: " + (a.get("code", "").strip().splitlines() or [""])[0][:80],
)
async def run_python(ctx: ToolContext, code: str, timeout: int | None = None) -> ToolResult:
    exec_dir = WORKSPACE_DIR / ".seek_exec"
    exec_dir.mkdir(exist_ok=True)
    script = exec_dir / f"run_{int(time.time() * 1000)}.py"
    script.write_text(code)
    t = int(timeout or settings.get("code.timeout_s", 120))
    return await _run(ctx, [settings.get("code.python", "python3"), str(script)], t)


@tool(
    "run_shell",
    """Run a shell command (bash) in the workspace directory on the machine running SEEK.
Use for git, package managers, build/test commands, and system inspection. Default timeout 120s.
For commands on a remote machine use machine_shell instead.""",
    {"properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}}, "required": ["command"]},
    risk="risky",
    category="code",
    summarize=lambda a: f"$ {a.get('command', '')[:100]}",
)
async def run_shell(ctx: ToolContext, command: str, timeout: int | None = None) -> ToolResult:
    t = int(timeout or settings.get("code.timeout_s", 120))
    return await _run(ctx, ["bash", "-lc", command], t)
