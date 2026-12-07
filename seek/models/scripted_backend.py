"""A backend that replays a fixed script of turns, with no language model.

Used to build reference trajectories: the agent loop runs for real (real tool calls, real tool
output, real history), only the "reasoning" is a known-good solution written by a programmer.
Trajectories made this way are labelled as scripted, so they can be told apart from model-generated
ones when you export training data.
"""
from __future__ import annotations

import asyncio

from .base import Backend, TurnResult

# A turn is (assistant_text, [(tool_name, arguments), ...]). The last turn has no calls.
Turn = tuple[str, list[tuple[str, dict]]]


class ScriptedBackend(Backend):
    name = "scripted"

    def __init__(self, turns: list[Turn], model: str = "reference-solutions"):
        super().__init__(model)
        self.turns = list(turns)
        self.i = 0

    @property
    def label(self) -> str:
        return "Scripted reference solutions (no language model)"

    async def turn(self, system, messages, tools, sink, cancel: asyncio.Event) -> TurnResult:
        if self.i >= len(self.turns):
            return TurnResult([{"type": "text", "text": "(script finished)"}], "end_turn", {}, self.model)
        text, calls = self.turns[self.i]
        self.i += 1
        content: list[dict] = [{"type": "text", "text": text}] if text else []
        for n, (name, args) in enumerate(calls):
            tid = f"toolu_ref_{self.i}_{n}"
            sink.tool_start(name, tid)
            content.append({"type": "tool_use", "id": tid, "name": name, "input": args})
        return TurnResult(content, "tool_use" if calls else "end_turn", {"input_tokens": 0, "output_tokens": 0}, self.model)
