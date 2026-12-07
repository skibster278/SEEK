"""Export SEEK's task trajectories as training data.

Every task SEEK completes is a (prompt, reasoning-with-tools, result) trajectory, and the
UI's thumbs-up / thumbs-down rating marks which ones were good. This export is the raw
material for fine-tuning your own model (see docs/TRAINING.md).

Each JSONL line has:
  messages  - SEEK's canonical transcript (images replaced with placeholders)
  chat      - the same conversation in the common open-model chat format
              (system/user/assistant/tool roles, assistant tool_calls), ready for TRL/Axolotl
  tools     - JSON schemas of the tools that were available
  source    - which backend produced the assistant turns. Check the provider's terms before
              training on outputs from a commercial model; many (Anthropic's included) restrict
              using outputs to build competing models.
"""
from __future__ import annotations

import json

from ..agent.loop import load_history
from ..agent.prompts import build_system_prompt
from ..db import get_db
from ..models.ollama_backend import to_ollama
from ..tools import registry


def _strip_images(blocks):
    out = []
    for b in blocks:
        if b.get("type") == "image":
            out.append({"type": "text", "text": "[image]"})
        elif b.get("type") == "tool_result" and isinstance(b.get("content"), list):
            out.append({**b, "content": _strip_images(b["content"])})
        elif b.get("type") in ("thinking", "redacted_thinking"):
            continue  # provider reasoning summaries are not training targets
        else:
            out.append(b)
    return out


def export_jsonl(min_rating: int = 0, only_source: str | None = None) -> str:
    tools = [t.spec() for t in registry.all()]
    system = build_system_prompt()
    lines = []
    for t in get_db().query("SELECT * FROM tasks WHERE rating >= ? AND title NOT LIKE '[eval]%' ORDER BY created", (min_rating,)):
        if only_source and only_source.lower() not in (t["backend"] or "").lower():
            continue
        hist = load_history(t["id"])
        if not hist:
            continue
        msgs = [{"role": m["role"], "content": _strip_images(m["content"])} for m in hist]
        chat = to_ollama(system, msgs)
        for c in chat:
            c.pop("images", None)
        lines.append(json.dumps({
            "id": t["id"], "title": t["title"], "rating": t["rating"], "source": t["backend"],
            "messages": msgs, "chat": chat, "tools": tools,
        }))
    return "\n".join(lines) + ("\n" if lines else "")
