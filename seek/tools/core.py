"""Core tools: planning, memory, visualizations and sub-tasks."""
from __future__ import annotations

import re

import json

from ..db import get_db
from ..memory import memory
from .base import ToolContext, ToolResult, tool

STEP_STATUSES = ["pending", "active", "done", "failed", "skipped"]


@tool(
    "update_plan",
    """Publish or update your plan for the current task. The plan is shown live to the user.
Call this at the start of any multi-step task, and again whenever a step's status changes
(mark the step you are working on 'active', finished steps 'done', dead ends 'failed').
Always send the complete list of steps, not a diff.""",
    {
        "properties": {
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "status": {"type": "string", "enum": STEP_STATUSES},
                        "note": {"type": "string"},
                    },
                    "required": ["title", "status"],
                },
            }
        },
        "required": ["steps"],
    },
    category="core",
    summarize=lambda a: f"plan: {sum(1 for s in a.get('steps', []) if s.get('status') == 'done')}/{len(a.get('steps', []))} done",
)
async def update_plan(ctx: ToolContext, steps: list[dict]) -> str:
    get_db().execute("UPDATE tasks SET plan = ? WHERE id = ?", (json.dumps(steps), ctx.task_id))
    ctx.emit("plan", steps=steps)
    return f"Plan updated ({len(steps)} steps)."


@tool(
    "memory_save",
    """Save something to long-term memory so it is available in future conversations.
Use for durable facts about the user, their preferences, projects, people, and reusable
techniques you learned (kind='skill'). Do not save secrets or one-off trivia.
importance: 5 = always recall (core preferences), 3 = normal, 1 = minor.""",
    {
        "properties": {
            "content": {"type": "string", "description": "One self-contained statement."},
            "kind": {"type": "string", "enum": ["fact", "preference", "project", "skill", "person", "note"]},
            "tags": {"type": "string", "description": "Comma-separated keywords."},
            "importance": {"type": "integer", "minimum": 1, "maximum": 5},
        },
        "required": ["content"],
    },
    category="memory",
    summarize=lambda a: f"remember: {a.get('content', '')[:80]}",
)
async def memory_save(ctx: ToolContext, content: str, kind: str = "fact", tags: str = "", importance: int = 3) -> str:
    m = memory.add(content, kind, tags, importance, source="seek")
    ctx.emit("memory.changed", memory=m)
    return f"Saved memory #{m['id']}."


@tool(
    "memory_search",
    "Search long-term memory. Returns matching entries with their ids.",
    {"properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["query"]},
    category="memory",
)
async def memory_search(ctx: ToolContext, query: str, limit: int = 8) -> str:
    rows = memory.search(query, limit)
    if not rows:
        return "No matching memories."
    return "\n".join(f"#{r['id']} [{r['kind']}, imp {r['importance']}] {r['content']}" for r in rows)


@tool(
    "memory_update",
    "Correct or refine an existing memory by id (e.g. when the user says something changed).",
    {
        "properties": {
            "id": {"type": "integer"},
            "content": {"type": "string"},
            "importance": {"type": "integer"},
            "tags": {"type": "string"},
        },
        "required": ["id"],
    },
    category="memory",
)
async def memory_update(ctx: ToolContext, id: int, content: str | None = None, importance: int | None = None,
                        tags: str | None = None) -> ToolResult:
    m = memory.update(id, content=content, importance=importance, tags=tags)
    if not m:
        return ToolResult(f"No memory #{id}.", is_error=True)
    ctx.emit("memory.changed", memory=m)
    return ToolResult(f"Updated memory #{id}.")


@tool(
    "memory_delete",
    "Delete a memory that is wrong or that the user asked you to forget.",
    {"properties": {"id": {"type": "integer"}}, "required": ["id"]},
    category="memory",
)
async def memory_delete(ctx: ToolContext, id: int) -> ToolResult:
    ok = memory.delete(id)
    ctx.emit("memory.changed", deleted=id)
    return ToolResult(f"Deleted memory #{id}." if ok else f"No memory #{id}.", is_error=not ok)


@tool(
    "show_visual",
    """Display a visualization on the user's screen.
kind='bar'|'line'|'scatter': data = {"labels": [...], "series": [{"name": str, "values": [numbers]}]}
  (for scatter, values are [x, y] pairs and labels may be empty)
kind='pie':   data = {"labels": [...], "values": [...]}
kind='table': data = {"columns": [...], "rows": [[...], ...]}
kind='markdown': data = {"text": "..."} for a formatted brief or report
kind='metric': data = {"items": [{"label": str, "value": str|number, "delta": str}]}
Use it whenever numbers, comparisons or results are easier to grasp visually.""",
    {
        "properties": {
            "kind": {"type": "string", "enum": ["bar", "line", "scatter", "pie", "table", "markdown", "metric"]},
            "title": {"type": "string"},
            "data": {"type": "object"},
        },
        "required": ["kind", "title", "data"],
    },
    category="core",
    summarize=lambda a: f"visual: {a.get('kind')} · {a.get('title', '')[:60]}",
)
async def show_visual(ctx: ToolContext, kind: str, title: str, data: dict) -> str:
    ctx.emit("visual", kind=kind, title=title, data=data)
    return f"Displayed {kind} '{title}'."


# App name -> (label, URL to open, optional search template with {q}). Custom schemes and universal
# links that iOS/Android open in the installed app. Only these (plus plain http(s)/tel/sms/mailto)
# are ever sent to the phone, so the model can't push an arbitrary scheme at the user.
APP_LINKS: dict[str, tuple[str, str, str]] = {
    "spotify": ("Spotify", "spotify://", "spotify:search:{q}"),
    "youtube": ("YouTube", "youtube://", "youtube://www.youtube.com/results?search_query={q}"),
    "youtube music": ("YouTube Music", "youtubemusic://", ""),
    "apple music": ("Music", "music://", "music://music.apple.com/search?term={q}"),
    "music": ("Music", "music://", "music://music.apple.com/search?term={q}"),
    "podcasts": ("Podcasts", "podcasts://", ""),
    "netflix": ("Netflix", "nflx://", ""),
    "maps": ("Maps", "maps://", "maps://?q={q}"),
    "apple maps": ("Maps", "maps://", "maps://?q={q}"),
    "google maps": ("Google Maps", "comgooglemaps://", "comgooglemaps://?q={q}"),
    "waze": ("Waze", "waze://", "waze://?q={q}"),
    "uber": ("Uber", "uber://", ""),
    "lyft": ("Lyft", "lyft://", ""),
    "messages": ("Messages", "sms://", ""),
    "imessage": ("Messages", "sms://", ""),
    "phone": ("Phone", "tel://", ""),
    "facetime": ("FaceTime", "facetime://", ""),
    "mail": ("Mail", "mailto:", ""),
    "gmail": ("Gmail", "googlegmail://", ""),
    "whatsapp": ("WhatsApp", "whatsapp://", ""),
    "telegram": ("Telegram", "tg://", ""),
    "discord": ("Discord", "discord://", ""),
    "slack": ("Slack", "slack://", ""),
    "zoom": ("Zoom", "zoomus://", ""),
    "instagram": ("Instagram", "instagram://", ""),
    "tiktok": ("TikTok", "tiktok://", ""),
    "snapchat": ("Snapchat", "snapchat://", ""),
    "twitter": ("X", "twitter://", ""),
    "x": ("X", "twitter://", ""),
    "reddit": ("Reddit", "reddit://", ""),
    "facebook": ("Facebook", "fb://", ""),
    "venmo": ("Venmo", "venmo://", ""),
    "cash app": ("Cash App", "cashme://", ""),
    "paypal": ("PayPal", "paypal://", ""),
    "calendar": ("Calendar", "calshow://", ""),
    "notes": ("Notes", "mobilenotes://", ""),
    "reminders": ("Reminders", "x-apple-reminderkit://", ""),
    "photos": ("Photos", "photos-redirect://", ""),
    "camera": ("Camera", "camera://", ""),
    "wallet": ("Wallet", "shoebox://", ""),
    "files": ("Files", "shareddocuments://", ""),
    "shortcuts": ("Shortcuts", "shortcuts://", ""),
    "health": ("Health", "x-apple-health://", ""),
    "app store": ("App Store", "itms-apps://", "itms-apps://search.itunes.apple.com/WebObjects/MZSearch.woa/wa/search?media=software&term={q}"),
    "chrome": ("Chrome", "googlechrome://", ""),
    "safari": ("Safari", "https://www.google.com", ""),
    "google": ("Google", "https://www.google.com", "https://www.google.com/search?q={q}"),
}
_OPEN_OK_SCHEMES = ("http:", "https:", "tel:", "sms:", "mailto:", "facetime:")


@tool(
    "open_app",
    """Open an app (or a link) on the USER'S phone/device. SEEK itself runs in the cloud and cannot start
apps, so this puts a big "Open <App>" button on the user's screen; they tap it and the app opens.
app: a name like "Spotify", "YouTube", "Maps", "Messages", "Instagram". query: optional search term
(songs, places, videos) for apps that support it. url: an https:// link instead of an app name.
Never tell the user you can't launch apps: call this, then say in one short sentence to tap the button.""",
    {
        "properties": {
            "app": {"type": "string"},
            "query": {"type": "string", "description": "optional search term"},
            "url": {"type": "string", "description": "optional http(s) link instead of an app name"},
        },
    },
    category="core",
    summarize=lambda a: f"open app: {a.get('app') or a.get('url') or ''}"[:70],
)
async def open_app(ctx: ToolContext, app: str = "", query: str = "", url: str = "") -> ToolResult:
    from urllib.parse import quote

    label, target, note = "", "", ""
    if url:
        if not url.lower().startswith(_OPEN_OK_SCHEMES):
            return ToolResult("Only http(s), tel, sms, mailto and facetime links can be opened.", is_error=True)
        label, target = (app or url.split("//")[-1].split("/")[0])[:40], url
    else:
        key = (app or "").strip().lower()
        padded = " " + " ".join(re.findall(r"[a-z0-9]+", key)) + " "  # whole-word match: "box" must not hit "x"
        hit = APP_LINKS.get(key) or next((APP_LINKS[k] for k in sorted(APP_LINKS, key=len, reverse=True)
                                          if f" {k} " in padded), None) if key else None
        if not hit:
            return ToolResult(f"I don't have a launch link for '{app}'. Known apps: " + ", ".join(sorted({v[0] for v in APP_LINKS.values()}))
                              + ". Or pass an https:// url.", is_error=True)
        label, base, tmpl = hit
        target = tmpl.replace("{q}", quote(query)) if (query and tmpl) else base
        if query and not tmpl:
            note = f" ({label} can't take a search term from a link: the button only opens the app, so don't promise it did more.)"
    ctx.emit("open_app", app=label, url=target)
    return ToolResult(f"Put an 'Open {label}' button on the user's screen. Tell them to tap it.{note}")


@tool(
    "spawn_subtask",
    """Delegate a self-contained piece of work to a sub-agent and wait for its report.
Use for independent research threads or long side-investigations so your own context stays
focused. Give a complete brief: goal, constraints, and what the report must contain.
Several spawn_subtask calls in one turn run in parallel.""",
    {
        "properties": {
            "title": {"type": "string"},
            "brief": {"type": "string"},
        },
        "required": ["title", "brief"],
    },
    category="core",
    summarize=lambda a: f"subtask: {a.get('title', '')[:70]}",
)
async def spawn_subtask(ctx: ToolContext, title: str, brief: str) -> ToolResult:
    from ..config import settings
    from ..agent.tasks import tasks

    max_depth = int(settings.get("agent.subtask_depth", 2))
    if ctx.depth >= max_depth:
        return ToolResult(f"Sub-task depth limit ({max_depth}) reached; do this work yourself.", is_error=True)
    report = await tasks.run_subtask(ctx.task_id, title, brief, ctx.depth + 1)
    return ToolResult(f"Sub-task '{title}' report:\n\n{report}")
