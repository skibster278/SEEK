"""Desktop control for Linux VMs (X11) over a transport: screenshots + xdotool input.

Requirements on the target machine: an X display (real, VNC-backed, or Xvfb), ``xdotool``
and ImageMagick (``import``) or ``scrot``. SEEK sends plain commands over SSH, so no agent
software needs to be installed or exposed on the VM.
"""
from __future__ import annotations

import base64
import io
import shlex

from PIL import Image

from .transport import CmdResult, LocalTransport, SSHTransport

MAX_W = 1280

XDO_KEYS = {
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "tab": "Tab",
    "backspace": "BackSpace", "delete": "Delete", "space": "space", "up": "Up", "down": "Down",
    "left": "Left", "right": "Right", "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "cmd": "super", "win": "super", "meta": "super", "control": "ctrl",
}


def normalize_keys(keys: str) -> str:
    combos = []
    for combo in keys.split():
        parts = [XDO_KEYS.get(p.lower(), p) for p in combo.split("+")]
        combos.append("+".join(parts))
    return " ".join(combos)


class DesktopSession:
    def __init__(self, transport: LocalTransport | SSHTransport, display: str = ":0"):
        self.t = transport
        self.display = display
        self.scale = 1.0
        self.size = (0, 0)

    async def _run(self, cmd: str, stdin: bytes | None = None, timeout: float = 30) -> CmdResult:
        r = await self.t.run(f"export DISPLAY={shlex.quote(self.display)}; {cmd}", stdin=stdin, timeout=timeout)
        return r

    async def check(self) -> str:
        r = await self._run("command -v xdotool >/dev/null && echo xdotool; (command -v import || command -v scrot) >/dev/null && echo shot; xdotool getdisplaygeometry")
        lines = r.text.split()
        missing = [n for n in ("xdotool", "shot") if n not in lines]
        if missing:
            raise RuntimeError("Target is missing: " + ", ".join("xdotool" if m == "xdotool" else "imagemagick or scrot" for m in missing)
                               + f". stderr: {r.stderr.decode(errors='replace')[:200]}")
        return r.text

    async def screenshot(self) -> tuple[bytes, int, int]:
        """Returns (jpeg bytes, width, height) of the (downscaled) screenshot and updates self.scale."""
        r = await self._run(
            "import -silent -window root png:- 2>/dev/null || "
            "(f=$(mktemp --suffix .png); scrot -o \"$f\" >/dev/null 2>&1 && cat \"$f\"; rm -f \"$f\")",
            timeout=30,
        )
        if r.code != 0 or not r.stdout:
            raise RuntimeError(f"Screenshot failed: {r.stderr.decode(errors='replace')[:300]}")
        img = Image.open(io.BytesIO(r.stdout)).convert("RGB")
        self.size = img.size
        self.scale = img.width / MAX_W if img.width > MAX_W else 1.0
        if self.scale != 1.0:
            img = img.resize((MAX_W, round(img.height / self.scale)), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        return buf.getvalue(), img.width, img.height

    def _xy(self, x: float, y: float) -> tuple[int, int]:
        return round(x * self.scale), round(y * self.scale)

    async def click(self, x: float, y: float, button: str = "left", double: bool = False) -> None:
        bx = {"left": 1, "middle": 2, "right": 3}.get(button, 1)
        X, Y = self._xy(x, y)
        reps = "--repeat 2 --delay 80 " if double else ""
        r = await self._run(f"xdotool mousemove --sync {X} {Y} click {reps}{bx}")
        if r.code:
            raise RuntimeError(r.stderr.decode(errors="replace"))

    async def move(self, x: float, y: float) -> None:
        X, Y = self._xy(x, y)
        await self._run(f"xdotool mousemove --sync {X} {Y}")

    async def drag(self, x1: float, y1: float, x2: float, y2: float) -> None:
        X1, Y1 = self._xy(x1, y1)
        X2, Y2 = self._xy(x2, y2)
        await self._run(f"xdotool mousemove --sync {X1} {Y1} mousedown 1 mousemove --sync {X2} {Y2} mouseup 1")

    async def type(self, text: str) -> None:
        # Text goes over stdin, never on a command line (keeps secrets out of `ps`).
        r = await self._run("xdotool type --delay 8 --file -", stdin=text.encode(), timeout=120)
        if r.code:
            raise RuntimeError(r.stderr.decode(errors="replace"))

    async def key(self, keys: str) -> None:
        r = await self._run(f"xdotool key --delay 40 -- {normalize_keys(keys)}")
        if r.code:
            raise RuntimeError(r.stderr.decode(errors="replace"))

    async def scroll(self, x: float, y: float, dy: int) -> None:
        X, Y = self._xy(x, y)
        button = 5 if dy > 0 else 4
        await self._run(f"xdotool mousemove --sync {X} {Y} click --repeat {min(abs(dy), 25)} --delay 30 {button}")

    async def shell(self, command: str, timeout: float = 120) -> CmdResult:
        return await self.t.run(command, timeout=timeout)

    async def close(self) -> None:
        await self.t.close()


def b64(data: bytes) -> str:
    return base64.standard_b64encode(data).decode()
