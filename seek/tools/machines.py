"""Tools for operating browsers and remote desktops the user has authorized.

Every call checks the machine's permissions, holds that machine's lock (one actor at a time),
and publishes a fresh screenshot to the UI so the user watches each action live.
"""
from __future__ import annotations

import re

import json
from typing import Awaitable, Callable

from ..machines.browser import BrowserSession
from ..machines.desktop import DesktopSession, b64
from ..machines.manager import machines
from ..vault import vault
from .base import ToolContext, ToolResult, tool

M = {"type": "string", "description": "Machine id from list_machines."}


async def _act(ctx: ToolContext, mid: str, capability: str, kind: str,
               fn: Callable[[object], Awaitable[str | None]], shot: bool = True) -> ToolResult:
    m = machines.check(mid, capability)
    if m["kind"] != kind:
        return ToolResult(f"Machine '{mid}' is a {m['kind']}, not a {kind}. Use the {m['kind']}_* tools.", is_error=True)
    async with machines.lock(mid):
        s = await machines.session(mid)
        note = await fn(s) or ""
        if not shot:
            return ToolResult(vault.scrub(note))
        data, w, h = await machines.capture(mid, ctx.task_id)
    info = note
    if isinstance(s, BrowserSession) and s.page:
        info = f"{note}\nURL: {s.page.url}\nTitle: {await s.page.title()}".strip()
    info += f"\nScreenshot {w}x{h} (coordinates for clicks are in this image's pixel space)."
    return ToolResult([
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64(data)}},
        {"type": "text", "text": vault.scrub(info)},
    ])


@tool("list_machines", "List the browsers and remote desktops you are authorized to operate, with their permissions, "
      "and the names of vault credentials available for each.", category="machines")
async def list_machines(ctx: ToolContext) -> str:
    rows = []
    for m in machines.list():
        p = m["permissions"]
        secrets = [s["name"] for s in vault.list() if not s["machines"] or m["id"] in s["machines"]]
        rows.append({
            "id": m["id"], "name": m["name"], "kind": m["kind"], "enabled": p["enabled"],
            "gui": p["allow_gui"], "shell": p.get("allow_shell", False),
            "allowed_domains": p.get("allowed_domains") or "any", "credentials": secrets,
        })
    return json.dumps(rows, indent=1) if rows else "No machines configured."


# ---- browser -------------------------------------------------------------
@tool("browser_open", "Navigate a browser to a URL and return a screenshot.",
      {"properties": {"url": {"type": "string"}, "machine": M}, "required": ["url"]},
      category="browser", summarize=lambda a: f"open {a.get('url')}")
async def browser_open(ctx: ToolContext, url: str, machine: str = "browser") -> ToolResult:
    if re.search(r"^(https?://)?([\w-]+\.)?(google\.[a-z.]+/search|bing\.com/search|duckduckgo\.com/\?|search\.yahoo\.com/search)", url.strip(), re.I):
        return ToolResult("Don't search through the browser (slow, and search engines block it). Use search_web, "
                          "or answer from what you know.", is_error=True)

    async def f(s: BrowserSession):
        await s.goto(url)
    return await _act(ctx, machine, "gui", "browser", f)


@tool("browser_read", """Read the current page: title, URL, visible text, and a numbered list of interactive
elements (links, buttons, inputs) with their center coordinates. Prefer acting on element
numbers from the latest browser_read; they are refreshed each call.""",
      {"properties": {"machine": M}}, category="browser", summarize=lambda a: "read page")
async def browser_read(ctx: ToolContext, machine: str = "browser") -> ToolResult:
    out: dict = {}

    async def f(s: BrowserSession):
        out.update(await s.read())
    await _act(ctx, machine, "gui", "browser", f, shot=False)
    # Bounded on purpose: this lands in the model's context on every following step, and on a free
    # tier's per-minute token budget a 15k-char page dump is what causes rate limits.
    elements = out.get("elements", [])
    els = "\n".join(f"[{e['i']}] <{e['tag']}{' ' + e['type'] if e['type'] else ''}> {e['label'][:60]}  @({e['x']},{e['y']})"
                    for e in elements[:40])
    if len(elements) > 40:
        els += f"\n…{len(elements) - 40} more elements (scroll, then browser_read again)"
    page_text = out.get("text", "") or ""
    if len(page_text) > 3500:
        page_text = page_text[:3500] + f"\n…[{len(page_text) - 3500} more chars on this page; use fetch_url for the full text]"
    text = (f"Title: {out.get('title')}\nURL: {out.get('url')}\nScroll: {out.get('scrollY')}/{out.get('height')}\n\n"
            f"TEXT:\n{page_text}\n\nINTERACTIVE ELEMENTS:\n{els}")
    return ToolResult(vault.scrub(text))


@tool("browser_click", "Click an element (by number from browser_read) or at x,y in screenshot coordinates.",
      {"properties": {"element": {"type": "integer"}, "x": {"type": "number"}, "y": {"type": "number"},
                      "button": {"type": "string", "enum": ["left", "right", "middle"]},
                      "double": {"type": "boolean"}, "machine": M}},
      risk="external", category="browser",
      summarize=lambda a: f"click #{a['element']}" if a.get("element") is not None else f"click ({a.get('x')},{a.get('y')})")
async def browser_click(ctx: ToolContext, element: int | None = None, x: float | None = None, y: float | None = None,
                        button: str = "left", double: bool = False, machine: str = "browser") -> ToolResult:
    if element is None and (x is None or y is None):
        return ToolResult("Give either element or both x and y.", is_error=True)

    async def f(s: BrowserSession):
        await s.click(x, y, element, button, double)
    return await _act(ctx, machine, "gui", "browser", f)


@tool("browser_type", "Type text into an element (by number) or into the focused field. clear=true empties it first; "
      "submit=true presses Enter afterwards. Never type passwords; use type_secret.",
      {"properties": {"text": {"type": "string"}, "element": {"type": "integer"}, "clear": {"type": "boolean"},
                      "submit": {"type": "boolean"}, "machine": M}, "required": ["text"]},
      risk="external", category="browser", summarize=lambda a: f"type '{a.get('text', '')[:50]}'")
async def browser_type(ctx: ToolContext, text: str, element: int | None = None, clear: bool = False,
                       submit: bool = False, machine: str = "browser") -> ToolResult:
    async def f(s: BrowserSession):
        await s.type(text, element, clear, submit)
    return await _act(ctx, machine, "gui", "browser", f)


@tool("browser_key", "Press keys in the browser, e.g. 'Enter', 'Control+a', 'Escape' (space-separated for a sequence).",
      {"properties": {"keys": {"type": "string"}, "machine": M}, "required": ["keys"]},
      risk="external", category="browser", summarize=lambda a: f"keys {a.get('keys')}")
async def browser_key(ctx: ToolContext, keys: str, machine: str = "browser") -> ToolResult:
    async def f(s: BrowserSession):
        await s.key(keys)
    return await _act(ctx, machine, "gui", "browser", f)


@tool("browser_scroll", "Scroll the page. amount in pixels: positive = down, negative = up.",
      {"properties": {"amount": {"type": "integer"}, "machine": M}, "required": ["amount"]},
      category="browser", summarize=lambda a: f"scroll {a.get('amount')}")
async def browser_scroll(ctx: ToolContext, amount: int, machine: str = "browser") -> ToolResult:
    async def f(s: BrowserSession):
        await s.scroll(amount)
    return await _act(ctx, machine, "gui", "browser", f)


@tool("browser_back", "Go back one page.", {"properties": {"machine": M}}, category="browser")
async def browser_back(ctx: ToolContext, machine: str = "browser") -> ToolResult:
    async def f(s: BrowserSession):
        await s.back()
    return await _act(ctx, machine, "gui", "browser", f)


@tool("browser_screenshot", "Take a screenshot of the browser's current page.", {"properties": {"machine": M}},
      category="browser")
async def browser_screenshot(ctx: ToolContext, machine: str = "browser") -> ToolResult:
    async def f(s):
        return None
    return await _act(ctx, machine, "gui", "browser", f)


# ---- desktop -------------------------------------------------------------
@tool("desktop_screenshot", "Take a screenshot of a remote desktop.", {"properties": {"machine": M}, "required": ["machine"]},
      category="desktop")
async def desktop_screenshot(ctx: ToolContext, machine: str) -> ToolResult:
    async def f(s):
        return None
    return await _act(ctx, machine, "gui", "desktop", f)


@tool("desktop_click", "Click on a remote desktop at x,y (screenshot coordinates).",
      {"properties": {"machine": M, "x": {"type": "number"}, "y": {"type": "number"},
                      "button": {"type": "string", "enum": ["left", "right", "middle"]}, "double": {"type": "boolean"}},
       "required": ["machine", "x", "y"]},
      risk="external", category="desktop", summarize=lambda a: f"click ({a.get('x')},{a.get('y')}) on {a.get('machine')}")
async def desktop_click(ctx: ToolContext, machine: str, x: float, y: float, button: str = "left",
                        double: bool = False) -> ToolResult:
    async def f(s: DesktopSession):
        await s.click(x, y, button, double)
    return await _act(ctx, machine, "gui", "desktop", f)


@tool("desktop_type", "Type text on a remote desktop at the current focus. Never type passwords; use type_secret.",
      {"properties": {"machine": M, "text": {"type": "string"}}, "required": ["machine", "text"]},
      risk="external", category="desktop", summarize=lambda a: f"type '{a.get('text', '')[:50]}' on {a.get('machine')}")
async def desktop_type(ctx: ToolContext, machine: str, text: str) -> ToolResult:
    async def f(s: DesktopSession):
        await s.type(text)
    return await _act(ctx, machine, "gui", "desktop", f)


@tool("desktop_key", "Press keys on a remote desktop, e.g. 'ctrl+l', 'Return', 'alt+F4' (space-separated sequence).",
      {"properties": {"machine": M, "keys": {"type": "string"}}, "required": ["machine", "keys"]},
      risk="external", category="desktop", summarize=lambda a: f"keys {a.get('keys')} on {a.get('machine')}")
async def desktop_key(ctx: ToolContext, machine: str, keys: str) -> ToolResult:
    async def f(s: DesktopSession):
        await s.key(keys)
    return await _act(ctx, machine, "gui", "desktop", f)


@tool("desktop_scroll", "Scroll at x,y on a remote desktop. amount in wheel clicks: positive = down.",
      {"properties": {"machine": M, "x": {"type": "number"}, "y": {"type": "number"}, "amount": {"type": "integer"}},
       "required": ["machine", "amount"]},
      category="desktop")
async def desktop_scroll(ctx: ToolContext, machine: str, amount: int, x: float = 640, y: float = 400) -> ToolResult:
    async def f(s: DesktopSession):
        await s.scroll(x, y, amount)
    return await _act(ctx, machine, "gui", "desktop", f)


@tool("desktop_drag", "Drag with the left mouse button from (x1,y1) to (x2,y2).",
      {"properties": {"machine": M, "x1": {"type": "number"}, "y1": {"type": "number"}, "x2": {"type": "number"},
                      "y2": {"type": "number"}}, "required": ["machine", "x1", "y1", "x2", "y2"]},
      risk="external", category="desktop")
async def desktop_drag(ctx: ToolContext, machine: str, x1: float, y1: float, x2: float, y2: float) -> ToolResult:
    async def f(s: DesktopSession):
        await s.drag(x1, y1, x2, y2)
    return await _act(ctx, machine, "gui", "desktop", f)


@tool("machine_shell", "Run a shell command on a remote desktop machine (requires the user to have enabled shell access).",
      {"properties": {"machine": M, "command": {"type": "string"}, "timeout": {"type": "integer"}},
       "required": ["machine", "command"]},
      risk="external", category="desktop", summarize=lambda a: f"{a.get('machine')}$ {a.get('command', '')[:80]}")
async def machine_shell(ctx: ToolContext, machine: str, command: str, timeout: int = 120) -> ToolResult:
    res: dict = {}

    async def f(s: DesktopSession):
        r = await s.shell(command, timeout)
        res["r"] = r
        return f"exit {r.code}\nstdout:\n{r.text[-15000:]}\nstderr:\n{r.stderr.decode(errors='replace')[-4000:]}"
    out = await _act(ctx, machine, "shell", "desktop", f, shot=False)
    out.is_error = res.get("r") is not None and res["r"].code != 0
    return out


@tool("type_secret", """Type a stored credential (by vault name) into a machine without revealing it to you.
For browsers give the element number of the field; for desktops focus the field first.""",
      {"properties": {"machine": M, "secret": {"type": "string"}, "element": {"type": "integer"},
                      "submit": {"type": "boolean"}}, "required": ["machine", "secret"]},
      risk="external", category="machines", summarize=lambda a: f"enter credential '{a.get('secret')}' on {a.get('machine')}")
async def type_secret(ctx: ToolContext, machine: str, secret: str, element: int | None = None,
                      submit: bool = False) -> ToolResult:
    if not vault.allowed_on(secret, machine):
        return ToolResult(f"Credential '{secret}' does not exist or is not authorized for machine '{machine}'.", is_error=True)
    value = vault.get(secret) or ""
    m = machines.check(machine, "gui")

    async def f(s):
        if m["kind"] == "browser":
            await s.type(value, element, clear=True, submit=submit)
        else:
            await s.type(value)
            if submit:
                await s.key("Return")
        return f"Entered credential '{secret}'."
    return await _act(ctx, machine, "gui", m["kind"], f)
