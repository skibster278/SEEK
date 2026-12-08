"""Offline backend: a deterministic intent router with no language model.

It exists so SEEK runs, demos and passes its end-to-end tests with no API key or GPU. It
drives the real tool loop (plans, memory, search, browser, code, visuals), but it does not
reason; it says so whenever it is asked something it cannot route.
"""
from __future__ import annotations

import asyncio
import re
import uuid

from .base import Backend, TurnResult

HELP = (
    "I'm running in **offline mode**: no reasoning model is connected, so I can only route simple commands "
    "to my tools. Try:\n"
    "- `remember that I prefer metric units`\n"
    "- `what do you remember about units`\n"
    "- `search the web for <topic>`\n"
    "- `open example.com`\n"
    "- `calculate 2**64 / 7`\n"
    "- `chart 3 7 2 9`\n"
    "- `list files`\n\n"
    "Connect a model in **Settings** (Claude via `ant auth login` or ANTHROPIC_API_KEY, or a local model via Ollama) "
    "for real reasoning, planning and research."
)


def _tool(name: str, args: dict) -> dict:
    return {"type": "tool_use", "id": f"toolu_off_{uuid.uuid4().hex[:10]}", "name": name, "input": args}


def _last_user_text(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m["role"] != "user":
            continue
        texts = [b["text"] for b in m["content"] if b.get("type") == "text" and not b["text"].startswith("<context>")]
        if texts:
            return texts[-1].strip()
    return ""


def _tool_rounds(messages: list[dict]) -> list[dict]:
    """Tool results received since the last real user text, oldest first."""
    rounds = []
    for m in reversed(messages):
        if m["role"] == "user":
            results = [b for b in m["content"] if b.get("type") == "tool_result"]
            if not results:
                break
            rounds.insert(0, results)
    return rounds


def _result_text(r: dict) -> str:
    c = r.get("content", "")
    if isinstance(c, list):
        return "\n".join(x.get("text", "") for x in c if x.get("type") == "text")
    return str(c)


class OfflineBackend(Backend):
    name = "offline"

    def __init__(self, model: str = "router-v1"):
        super().__init__(model)

    @property
    def label(self) -> str:
        return "Offline router (no language model)"

    def route(self, text: str, rounds: list) -> tuple[str, list[dict]]:
        t = text.lower()
        n = len(rounds)
        if (re.search(r"\b(?:guess|crack|brute[ -]?force)\b", t)
                and re.search(r"\b(?:password|passcode|pin)\b", t)):
            return ("Is this a fictional password puzzle using made-up data, or a real account? "
                    "Please do not share any password you actually use. "
                    "Offline mode can ask this clarification; connect a reasoning model to work "
                    "through fictional clues. For a real account, use password reset or account recovery."), []
        if m := re.match(r"(?:please )?remember(?: that)? (.+)", text, re.I | re.S):
            if n == 0:
                return "Saving that to long-term memory.", [_tool("memory_save", {"content": m.group(1).strip(), "kind": "fact", "importance": 3})]
            return "Got it — it's in my long-term memory. You can edit it in the Memory panel.", []
        if re.search(r"what do you (remember|know)|recall", t):
            if n == 0:
                q = re.sub(r".*(remember|know|recall)( about)?", "", text, flags=re.I).strip(" ?") or "user"
                return "", [_tool("memory_search", {"query": q})]
            return "Here's what I have:\n\n" + _result_text(rounds[-1][0]), []
        if m := re.match(r"(?:search(?: the web)?(?: for)?|look up|research)\s+(.+)", text, re.I):
            q = m.group(1).strip()
            if n == 0:
                plan = [{"title": f"Search: {q}", "status": "active"}, {"title": "Read the top source", "status": "pending"},
                        {"title": "Report", "status": "pending"}]
                return "Starting research.", [_tool("update_plan", {"steps": plan}), _tool("search_web", {"query": q, "count": 5})]
            if n == 1:
                res = _result_text(rounds[-1][-1])
                urls = re.findall(r"^(https?://\S+)$", res, re.M)
                if not urls:
                    return "The search returned nothing I could open:\n\n" + res[:1500], []
                plan = [{"title": f"Search: {q}", "status": "done"}, {"title": "Read the top source", "status": "active"},
                        {"title": "Report", "status": "pending"}]
                return f"Reading {urls[0]}", [_tool("update_plan", {"steps": plan}), _tool("fetch_url", {"url": urls[0], "max_chars": 3000})]
            page = _result_text(rounds[-1][-1])
            plan = [{"title": f"Search: {q}", "status": "done"}, {"title": "Read the top source", "status": "done"},
                    {"title": "Report", "status": "done"}]
            excerpt = "\n".join(l for l in page.splitlines() if len(l.strip()) > 40)[:1200]
            return ("Offline mode can't synthesize, but here is the top source's opening text:\n\n> "
                    + excerpt.replace("\n", "\n> "), [_tool("update_plan", {"steps": plan})] if n == 2 else [])
        if m := re.match(r"(?:open|go to|browse(?: to)?|navigate to)\s+(\S+)", text, re.I):
            if n == 0:
                return "Opening it in the sandbox browser.", [_tool("browser_open", {"url": m.group(1)})]
            r = rounds[-1][0]
            if r.get("is_error"):
                return "I couldn't open it:\n\n" + _result_text(r)[:400], []
            return "The page is open; the live screen is in the Screen panel.\n\n" + _result_text(r)[:400], []
        if m := re.match(r"(?:calculate|compute|eval(?:uate)?)\s+(.+)$|what(?:'s| is)\s+(.+)$", text, re.I):
            expr = (m.group(1) or m.group(2)).strip().rstrip(" ?.!")
            expr = re.sub(r"\s*,?\s*exactly\s*$", "", expr, flags=re.I).rstrip(" ?.!")
            if n == 0:
                return "", [_tool("run_python", {"code": f"print({expr})"})]
            return "Result:\n\n```\n" + _result_text(rounds[-1][0]) + "\n```", []
        if m := re.search(r"```(?:python)?\n(.+?)```", text, re.S):
            if n == 0:
                return "Running it.", [_tool("run_python", {"code": m.group(1)})]
            return "```\n" + _result_text(rounds[-1][0]) + "\n```", []
        if m := re.match(r"(?:\$|shell:)\s*(.+)", text, re.I | re.S):
            if n == 0:
                return "", [_tool("run_shell", {"command": m.group(1)})]
            return "```\n" + _result_text(rounds[-1][0]) + "\n```", []
        if re.match(r"(chart|plot|graph|visuali[sz]e)\b", t):
            if n == 0:
                nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", text)] or [3, 7, 4, 9, 6]
                data = {"labels": [f"#{i+1}" for i in range(len(nums))], "series": [{"name": "values", "values": nums}]}
                return "Here's the chart.", [_tool("show_visual", {"kind": "bar", "title": "Your numbers", "data": data})]
            return "Displayed.", []
        if re.match(r"list (the )?files", t):
            if n == 0:
                return "", [_tool("list_files", {})]
            return "Workspace files:\n\n```\n" + _result_text(rounds[-1][0]) + "\n```", []
        if re.match(r"(list|show) (the )?machines", t):
            if n == 0:
                return "", [_tool("list_machines", {})]
            return "```json\n" + _result_text(rounds[-1][0]) + "\n```", []
        if re.match(r"(hi|hello|hey|yo)\b", t):
            return "Hello. SEEK online — offline mode.\n\n" + HELP, []
        return HELP, []

    async def turn(self, system, messages, tools, sink, cancel) -> TurnResult:
        text, calls = self.route(_last_user_text(messages), _tool_rounds(messages))
        allowed = {t.name for t in tools}
        calls = [c for c in calls if c["name"] in allowed]
        for i in range(0, len(text), 24):  # stream for a realistic UI
            if cancel.is_set():
                return TurnResult([], "cancelled", model=self.model)
            sink.text(text[i:i + 24])
            await asyncio.sleep(0.01)
        for c in calls:
            sink.tool_start(c["name"], c["id"])
        content = ([{"type": "text", "text": text}] if text else []) + calls
        return TurnResult(content, "tool_use" if calls else "end_turn", {"input_tokens": 0, "output_tokens": 0}, self.model)
