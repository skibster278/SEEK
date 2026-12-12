# SEEK — Specialized Enhanced Engineered King

SEEK is a personal AI operator: an agent system with its own orchestration loop, long-term
memory, tool system, machine/browser control, approval and audit layer, evaluation harness and
a real-time 3D interface. It plans multi-step work, carries it out with tools while you watch,
verifies its results, and lets you interrupt or steer at any moment.

**Honest framing:** SEEK's agent loop, memory, tools, machine control, UI and evals are SEEK's
own code (this repository). The *reasoning* comes from a pluggable language-model backend:
Claude through the Anthropic API by default, a free cloud option through Groq (no credit card),
or open-weight models you run locally through Ollama, including models you fine-tune yourself.
The UI always shows which backend is reasoning.
SEEK is not a new foundation model; [docs/TRAINING.md](docs/TRAINING.md) explains what it would take to
give it independent weights and lays out a practical path.

![SEEK interface](docs/img/seek-ui.png)

## Launch

Requirements: Python 3.11+, a modern browser (Chrome/Edge for voice input).

```bash
./seek.sh --open
```

This creates `.venv`, installs dependencies and Chromium (first run only), starts SEEK on
`http://localhost:7777`, and prints a URL that contains your local access token.

**Connect a reasoning backend** (pick one):

| Backend | Setup | Notes |
|---|---|---|
| Claude (default) | `ant auth login`, or `export ANTHROPIC_API_KEY=...`, before starting | Best results. Model, effort and options in Settings. |
| Groq (free) | Free key at [console.groq.com](https://console.groq.com), no card needed: `export GROQ_API_KEY=...`, choose **Groq** in Settings | Real cloud reasoning (default `openai/gpt-oss-20b`; `llama-3.1-8b-instant`, `llama-3.3-70b` and `gpt-oss-120b` are selectable, and SEEK skips any model your key can't use) at no cost, rate-limited. Any other OpenAI-compatible endpoint works too via `groq.base_url`. |
| Local model | Install [Ollama](https://ollama.com), `ollama pull qwen3:8b`, choose **Ollama** in Settings | Runs fully on your machine; capability depends on the model. |
| Offline | `./seek.sh --backend offline` | No model: routes simple commands to tools. For demos and tests. |

Other commands:

```bash
python -m seek doctor               # check backends, browser and desktop prerequisites
python -m seek eval core            # run an evaluation suite (also: agentic)
python -m seek practice -n 50       # self-practice on auto-graded tasks; verified wins become training data
python -m seek export out.jsonl     # export rated trajectories as training data
python -m seek token                # print the access token
python -m pytest -q                 # run the test suite
```

## What SEEK can do today

Everything below is implemented and covered by the automated tests, except where noted.

- **Agent loop:** a think, act, observe loop with streamed text and reasoning summaries, parallel tool
  calls, live plan updates, a step budget, and recovery. Tool errors go back to the model with
  guidance, a tool that keeps failing triggers a change of approach, transient API errors are
  retried with backoff, and a history interrupted mid-action is repaired.
- **Multiple tasks:** several tasks can run at once, each with its own history. Sub-agents
  (`spawn_subtask`) handle delegated work. Messages you send while a task is running reach it at its
  next step. You can stop one task (Esc) or everything (Esc twice / STOP ALL).
- **Research:** Anthropic's hosted web search and fetch (Claude backend), plus SEEK's own
  `search_web` / `fetch_url` for any backend (DuckDuckGo by default, or Brave with `BRAVE_API_KEY`).
- **Code and files:** runs Python and shell in the workspace with timeouts, and reports which files
  changed. Reads, writes and edits files, profiles CSVs, and lets the model see images. Uploads arrive
  by drag-and-drop.
- **Visualizations:** bar, line, scatter and pie charts, tables, metric cards and Markdown briefs,
  rendered live in the transcript and the Visuals panel.
- **Memory:** a local SQLite/FTS5 long-term memory. Relevant entries are recalled automatically each
  turn, SEEK saves and corrects its own memories, and you can browse, search, edit and delete them in
  the Memory panel.
- **Browser control:** a Playwright-driven Chromium with an isolated persistent profile (so your
  sign-ins persist), or any cloud/remote browser over CDP (Browserbase, Steel, a Chrome you started
  with `--remote-debugging-port`). SEEK can open pages, read text and numbered elements, click, type,
  press keys, scroll and go back. Per-machine domain allowlists are enforced on every navigation.
- **Remote desktop control:** Linux/X11 machines over SSH (key auth with host-key verification) using
  screenshots and xdotool, or this computer's display. SEEK can click, type, send keys, scroll, drag,
  and run shell commands if you allow it.
- **Live screen and takeover:** every action streams a screenshot to the Screen panel, and a live view
  is available at about 1.5 fps. Click, scroll or type on the image to drive the machine yourself.
- **Control and safety:** each machine has its own permissions (enabled, screen control, shell,
  approval policy, allowed domains). Risky actions go through an approval flow (approve once, allow
  for the task, or deny with a note). Credentials live in an encrypted vault that the model can never
  read; `type_secret` enters them and outputs are scrubbed. Every action is audit-logged. The server
  binds to localhost and requires a token.
- **Voice:** push-to-talk or continuous conversation mode with barge-in. Replies are spoken with code
  and URLs stripped out, and the orb reacts to your microphone level. Two TTS engines, switchable in
  Settings → Voice: the browser's own speech engine (instant, offline, robotic), or a free realistic
  voice (Microsoft Edge's neural "read aloud" voices via `edge-tts` — no key, no account; British
  male `en-GB-RyanNeural` by default, several other accents/genders available), streamed from the
  server over `/api/tts` and falling back to the browser voice automatically if that network path
  isn't reachable.
- **3D interface:** a Three.js intelligence core (shader-displaced fresnel sphere, particle field,
  orbital rings) whose color and motion follow SEEK's state (idle, thinking, acting, waiting,
  speaking, error). Pulses fire on tool calls and satellites mark running tasks. It needs no
  post-processing, auto-downgrades on slow GPUs and pauses in background tabs.
- **Phone app:** SEEK is a PWA — "Add to Home Screen" on iPhone/Android for a full-screen app icon,
  plus real Web Push (VAPID, no third-party push service) so SEEK can notify your phone when it
  needs an approval. See [docs/MACHINES.md#phone-pwa](docs/MACHINES.md#phone-pwa) for the HTTPS
  requirement to reach SEEK from a phone that isn't the machine it runs on.
- **Extensibility:** drop a `.py` file with an `@tool` function into `plugins/` and click Reload. New
  model backends are a single class. Tools can be enabled or disabled live.
- **Owner control:** set your name and standing instructions in Settings → Owner. They go into SEEK's
  system prompt word for word on every backend, and into exported training data.
- **Self-practice:** `seek practice` generates unlimited auto-graded tasks — data analysis, log search,
  algorithms (Dijkstra), coding against hidden tests, bug fixing, and an authorized local
  brute-force demo against a toy login service SEEK builds and tears down on `127.0.0.1` — and keeps
  only verified successes as training data. `seek bootstrap` produces thousands more real tool-use
  trajectories with no model at all, by replaying each task's reference solution through the real
  agent loop. `training/SEEK_finetune.ipynb` fine-tunes your own model on that data on a free Colab
  or Kaggle GPU ([docs/TRAINING.md](docs/TRAINING.md)).
- **Evaluation and learning:** JSON eval suites with programmatic checks and LLM-judge rubrics, results
  stored and browsable in the UI, 👍/👎 ratings on tasks, and export of rated trajectories in a
  fine-tuning-ready format.

## Limits (real, current)

- Reasoning quality is the backend's. The offline router does not reason.
- Desktop control covers **Linux/X11** only. Wayland sessions, Windows and macOS are not supported yet;
  use their browsers through CDP in the meantime.
- Code execution runs on the host as your user. It is gated by approvals, but it is **not a sandbox**.
  Run SEEK inside a VM or container if you want isolation.
- Voice input relies on the browser's Web Speech API (Chrome, Edge or Safari; not Firefox).
  There is no wake word yet.
- The realistic voice engine speaks through a free provider chain the server tries in order:
  Microsoft Edge neural voices (best quality, British male by default, via `speech.platform.bing.com`
  over a WebSocket some hosts block), then Google Translate TTS (a British *accent*, plain HTTPS, very
  widely reachable), then the device's own speech engine in the browser. All three are free and
  unofficial, so any one can change without notice — the chain degrades automatically so SEEK keeps
  talking. Settings → Voice → **Test voice** checks the whole path on the current device.
- Claude still applies Anthropic's own usage policies. SEEK adds no topic restrictions of its own and
  is instructed to answer directly without lecturing. If the provider declines a request, SEEK says
  that plainly. A local backend puts that layer under your control.
- The vault key is stored next to the vault unless you set `SEEK_VAULT_KEY`
  (see [docs/MACHINES.md](docs/MACHINES.md#credentials)).

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): components, event flow, data, design decisions
- [docs/MACHINES.md](docs/MACHINES.md): connecting VMs, cloud browsers and accounts securely
- [docs/EXTENDING.md](docs/EXTENDING.md): adding tools, backends, eval suites
- [docs/TRAINING.md](docs/TRAINING.md): the honest path to SEEK's own model weights
- [docs/ROADMAP.md](docs/ROADMAP.md): next concrete steps

## Keyboard

`Enter` send · `Shift+Enter` newline · `Esc` stop current task / silence voice · `Esc Esc` stop
everything · `Ctrl+K` new task · `Ctrl+M` talk


## Voice-first behavior (v0.4.x)

- **Speaks as it writes** — sentence by sentence, replies are brief (about 30 words) unless you ask for detail.
- **Cut him off** — tap the mic (a red stop square while he talks/works) or the empty screen.
- **Smart routing** (Fireworks) — a fast model for chat and simple facts, `kimi-k3` automatically for hard or long
  requests (code, analysis, comparisons, planning, "think hard"). Pin a model in Settings to disable routing.
- **Safety net** — if the main provider fails and `GROQ_API_KEY` is also set, SEEK falls back to Groq.
- **Tool budget** — in voice mode SEEK stops searching after 4 tool rounds or 40s and answers with what it has.
- **Opens apps** — `open_app` puts an "Open Spotify" style button on your phone to tap.
