"""open_app: SEEK runs in the cloud, so it asks the phone to show an 'Open <App>' button."""
from seek.tools import registry
from seek.tools.base import ToolContext


class Ctx:
    task_id = "t"

    def __init__(self):
        self.events = []

    def emit(self, type_, **data):
        self.events.append((type_, data))


async def run(**kw):
    ctx = Ctx()
    fn = registry.get("open_app")
    res = await fn.fn(ctx, **kw) if hasattr(fn, "fn") else await fn.handler(ctx, **kw)
    return ctx, res


async def test_known_app_with_search_query():
    ctx, res = await run(app="Spotify", query="Drake")
    assert ctx.events == [("open_app", {"app": "Spotify", "url": "spotify:search:Drake"})]
    assert not res.is_error


async def test_app_name_inside_a_sentence_and_no_substring_false_positives():
    ctx, _ = await run(app="launch youtube please")
    assert ctx.events[0][1]["app"] == "YouTube"
    ctx, res = await run(app="box")  # "x" is a known app, but only as a whole word
    assert res.is_error and not ctx.events


async def test_dangerous_schemes_and_unknown_apps_are_refused():
    ctx, res = await run(url="javascript:alert(1)")
    assert res.is_error and not ctx.events
    ctx, res = await run(url="data:text/html,hi")
    assert res.is_error and not ctx.events
    ctx, res = await run(app="definitely-not-an-app")
    assert res.is_error and "Known apps" in res.as_blocks()[0]["text"]


async def test_plain_https_link_is_allowed():
    ctx, res = await run(url="https://example.com/x")
    assert ctx.events[0][1]["url"] == "https://example.com/x" and not res.is_error
