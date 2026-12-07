# SEEK architecture

```
 Browser UI (web/)                                  SEEK server (seek/)                          The world
┌──────────────────────────┐   REST + WebSocket    ┌─────────────────────────────────────┐
│ 3D core (Three.js)       │◄────── events ────────│ EventBus ◄─ everything publishes     │
│ transcript / plan / feed │─────── commands ─────►│ server.py (FastAPI, token auth)      │
│ screen viewer + takeover │                       │                                      │
│ approvals, memory, ...   │                       │ TaskManager ── Agent loop ─┬─ Backend ├──► Claude API / Ollama / offline
│ voice (Web Speech API)   │                       │   (parallel tasks,         │          │
└──────────────────────────┘                       │    steering, stop)         ├─ Tools ──┼──► web, files, code
                                                   │                            │  ├ approvals│
                                                   │                            │  └ vault    ├──► MachineManager ──► Playwright (local / CDP)
                                                   │ MemoryStore (SQLite FTS5)  │             │                  └─► SSH / local + xdotool
                                                   │ Evals · Trajectory export  │             │
                                                   └─────────────────────────────────────┘
```

## The agent loop (`seek/agent/loop.py`)

1. **Build the turn.** Recall memories relevant to the message (FTS5 BM25 blended with
   importance and recency, plus every importance-5 memory) and assemble a `<context>` block
   (time, host, backend, machines, memories). Append `[context, images, user text]` as the user
   turn.
2. **Think.** Call the backend with the byte-stable system prompt, the full history and the active
   tool specs. Text and reasoning summaries stream to the UI as `token`/`thinking` events.
3. **Act.** Run every `tool_use` block in parallel. For each call SEEK validates the input against the
   tool's JSON schema, checks the approval policy (the call waits on the UI if needed), runs the
   handler, scrubs vault secrets from the output, audit-logs the call, and publishes
   `tool.start`/`tool.end`.
4. **Observe.** Append all results in one user turn, together with any messages you sent while SEEK
   was working (live steering), and loop.
5. **Stop** on a final answer, a refusal (reported as the provider's decision), the step budget, or
   cancellation.

**Recovery:** tool exceptions become `is_error` results the model can react to. After 3 failures
of the same tool, SEEK appends an instruction to change approach. Retryable backend errors are
retried with exponential backoff. If a task is interrupted, `repair()` answers dangling
tool calls with "interrupted" results so the conversation stays valid and can continue.
Tasks that were running when the server died are repaired on the next start.

**History is append-only.** Past turns are never rewritten. This keeps Claude's signed thinking
blocks valid and the prompt cache warm. Long browser sessions use the API's server-side
context editing (clearing old tool results) instead of client-side rewriting.

## Canonical message format

SEEK stores conversations as Anthropic-style content blocks (`text`, `image`, `tool_use`,
`tool_result`, `thinking`, ...). Backends translate this format to their own: `ollama_backend.to_ollama`
is the reference translation, and the training export reuses it.

## Data (`data/`, git-ignored)

| File | Contents |
|---|---|
| `seek.db` | tasks, messages, events (for replay), memories + FTS index, machines, audit log, eval runs |
| `settings.json` | editable settings (UI → Settings) |
| `token` | local access token (mode 600) |
| `vault.json` / `vault.key` | encrypted credentials / key (mode 600) |
| `browsers/<id>/` | isolated Chromium profiles |
| `workspace/` | SEEK's working directory: files it creates, `uploads/` from you |

## Interface performance

The 3D core uses one shader sphere (about 3–13k triangles), a single points draw call (900–2,600
points), a few line meshes and additive sprites. There is no post-processing and no shadows. The
renderer caps the pixel ratio (1 on low quality), measures frame time for the first ~150 frames, and
drops to low quality below ~42 fps. Panel blur (`backdrop-filter`) is enabled only on high quality,
because blurring over a WebGL canvas is costly on integrated GPUs. Rendering stops while the tab is
hidden. Streaming tokens are rendered at most once per animation frame.

## Key decisions

- **Own the loop rather than use a hosted agent runtime:** approvals, live steering, machine locks
  and multi-backend support all need control over each step.
- **Python + FastAPI + vanilla ES modules:** no frontend build step. Three.js is vendored, so the UI
  works offline.
- **SQLite for everything:** zero setup, inspectable, easy to back up (copy `data/`).
- **Desktop control via SSH + xdotool:** the VM needs no SEEK agent installed and no extra open
  port, and authentication is standard SSH keys with host-key verification.
