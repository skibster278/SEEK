# Roadmap: next concrete steps

Ordered by value per effort.

## Capability
1. **Run the `agentic` eval suite with Claude** and tune `agent/prompts.py` and the tool descriptions
   against it. Add 20–30 cases drawn from your own real tasks.
2. **Anthropic computer-use toolset** for desktops. Claude is trained on that tool shape, so
   click accuracy should improve over SEEK's generic click/type tools. Keep the generic tools for
   other backends.
3. **Conversation compaction** for very long tasks: summarize old turns into a new thread while
   keeping the full history in SQLite.
4. **MCP client support:** load any Model Context Protocol server as a tool source (GitHub,
   Slack, databases) alongside plugins.
5. **Vector memory:** add an embedding retriever next to FTS5 (`memory.py` has a single search entry
   point), plus automatic end-of-task memory consolidation ("what did I learn?").
6. **Scheduled and background tasks** (cron-style) with a notification when they finish.

## Machines
7. **Windows and macOS desktops:** a small signed SEEK node agent (screenshot + input over an SSH
   tunnel or mTLS websocket), or a VNC/RDP client bridge.
8. **Container sandbox for `run_python`/`run_shell`** (Docker or gVisor) with a network policy, so
   `auto` approval becomes safe for code.
9. **Per-domain approval rules** (for example "never ask on docs.python.org, always ask on bank.com")
   and spending limits for purchase flows.

## Interface
10. **Server-side speech:** Whisper or another STT model for Firefox support, a wake word, and
    neural TTS with real audio-level reactivity for the core.
11. **Screen recording** of each task (screenshots to video) for review, and a replay timeline.
12. **Mobile layout and a PWA** for approvals on your phone.

## Intelligence you own
13. Run the free loop in [TRAINING.md](TRAINING.md): `seek bootstrap` for volume, `seek practice` for
    real reasoning, then fine-tune, then compare, then repeat.
14. Add practice families that mirror your real work (web research with known answers, browser
    form-filling on local test sites, multi-file refactors with test suites). The pentest-style
    `brute_force_login` family (a local, self-owned, self-terminating demo target) is a template for
    more authorized security-testing practice: SSRF/path-traversal demos against a local toy
    server, a rate-limiting-bypass demo, a dependency-confusion demo — always a target SEEK creates
    and owns on localhost for the duration of one task, never a real external site.
15. Automate training on Kaggle through its API (`kaggle kernels push`), so the loop runs unattended.
16. DPO from passing and failing attempt pairs, then GRPO with the practice checks as rewards.
