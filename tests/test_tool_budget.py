"""Voice mode must never turn a spoken question into a long tool crawl: after a few tool rounds the
model loses its tools and is told to answer with what it has."""
import asyncio

import pytest

from seek.agent.loop import QUICK_STOP, Agent
from seek.agent.tasks import TaskManager
from seek.config import settings
from seek.models.base import Backend, TurnResult


@pytest.fixture(autouse=True)
def _restore_settings():
    yield
    settings.update({"ui": {"minimal": True}, "agent": {"max_steps": 40, "quick_steps": 4, "quick_seconds": 40}})


class Crawler(Backend):
    """Keeps calling a tool forever unless it is given no tools; then it answers."""
    name = "crawler"

    def __init__(self):
        super().__init__("crawler-1")
        self.tool_counts = []
        self.saw_stop_nudge = False

    async def turn(self, system, messages, tools, sink, cancel):
        self.tool_counts.append(len(tools))
        last = messages[-1]["content"]
        if any(b.get("type") == "text" and QUICK_STOP in b.get("text", "") for b in last if isinstance(b, dict)):
            self.saw_stop_nudge = True
        if tools:
            return TurnResult([{"type": "tool_use", "id": f"c{len(self.tool_counts)}", "name": "current_time",
                                "input": {}}], "tool_use", {}, self.model)
        return TurnResult([{"type": "text", "text": "Best guess: a child actor."}], "end_turn", {}, self.model)


async def _run(minimal: bool):
    settings.update({"ui": {"minimal": minimal}, "agent": {"quick_steps": 3, "quick_seconds": 60, "max_steps": 40}})
    manager = TaskManager()
    task = manager.create("budget")
    backend = Crawler()
    agent = Agent(task["id"], backend)
    text = await asyncio.wait_for(agent.run_turn("Who is Sebastian Berry?"), 20)
    return backend, text


async def test_voice_mode_forces_an_answer_after_the_tool_budget():
    backend, text = await _run(minimal=True)
    assert text == "Best guess: a child actor."
    assert backend.tool_counts[-1] == 0                       # the last call had no tools
    assert sum(1 for n in backend.tool_counts if n) <= 3      # at most quick_steps tool rounds
    assert backend.saw_stop_nudge


async def test_normal_mode_is_not_limited():
    settings.update({"ui": {"minimal": False}, "agent": {"quick_steps": 3, "max_steps": 6}})
    manager = TaskManager()
    task = manager.create("nolimit")
    backend = Crawler()
    await asyncio.wait_for(Agent(task["id"], backend).run_turn("keep going"), 20)
    assert sum(1 for n in backend.tool_counts if n) == 6      # runs to max_steps, unthrottled
