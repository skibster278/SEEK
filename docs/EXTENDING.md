# Extending SEEK

## Add a tool (no restart)

Create `plugins/my_tools.py`:

```python
from seek.tools import ToolResult, tool

@tool(
    "github_issues",
    "List open issues for a GitHub repo (owner/name).",
    {"properties": {"repo": {"type": "string"}}, "required": ["repo"]},
    risk="safe",            # safe | risky (local side effects) | external (remote machines/accounts)
    category="dev",
)
async def github_issues(ctx, repo: str):
    import httpx2 as httpx
    async with httpx.AsyncClient() as c:
        r = await c.get(f"https://api.github.com/repos/{repo}/issues?state=open")
    if r.status_code != 200:
        return ToolResult(f"GitHub returned {r.status_code}", is_error=True)
    return "\n".join(f"#{i['number']} {i['title']}" for i in r.json()[:30])
```

Click **Tools → reload plugins**. Sync functions work too (they run in a thread). A handler can
return a string, a dict (serialized to JSON), or a `ToolResult` with content blocks (for example
an image). `ctx.emit("visual", ...)` pushes UI events and `ctx.task_id` identifies the task.
Errors are reported to the model and do not crash the task, so raise freely.

Guidelines for good tools: write the description for the model (when to use the tool and what it
returns), keep inputs few and typed, return concise text, and return actionable error messages
such as "X not found; try Y".

## Add a model backend

Subclass `seek.models.base.Backend`, implement `turn()` (translate SEEK's canonical messages in,
stream through `sink`, return a `TurnResult` with canonical content blocks), and register it in
`seek/models/__init__.py:BACKENDS`. `ollama_backend.py` is a complete roughly 150-line example,
including tool-call translation. Any server with a native API (vLLM, llama.cpp server, another
provider's SDK) can be added this way.

## Add an evaluation suite

Create `evals/suites/<name>.json`:

```json
{"name": "mine", "cases": [
  {"id": "csv-sum", "requires": "llm",
   "setup_files": {"eval/x.csv": "a,b\n1,2\n3,4\n"},
   "prompt": "What is the sum of column b in eval/x.csv?",
   "checks": [{"type": "contains", "value": "6"}, {"type": "tool_called", "value": "read_file"}]}
]}
```

Run it with `python -m seek eval mine` or from the Evals panel. The check types are listed in
`seek/evals/runner.py`. Run suites before and after every prompt, tool or model change. That is
how you find out whether a change actually helped.

## Change SEEK's personality or rules

The system prompt lives in `seek/agent/prompts.py`. Keep it free of timestamps and per-request
data so prompt caching keeps working; per-turn context belongs in `context_block()`.

## UI

Plain ES modules in `web/js/` with no build step. Edit them and reload the page. `app.js` handles
events and panels, `core3d.js` the 3D core, `voice.js` speech, and `render.js` Markdown and charts.
