"""SEEK configuration: data directory, persisted settings, and the local auth token.

Settings live in ``<data_dir>/settings.json`` and can be edited from the UI.
Secrets (API keys, account passwords) never live in settings: API keys come from
the environment, and account credentials live in the vault (see ``vault.py``).
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("SEEK_DATA_DIR", ROOT / "data")).resolve()
WORKSPACE_DIR = DATA_DIR / "workspace"
PLUGINS_DIR = Path(os.environ.get("SEEK_PLUGINS_DIR", ROOT / "plugins")).resolve()
WEB_DIR = ROOT / "web"

DEFAULTS: dict[str, Any] = {
    # Which reasoning backend drives the agent loop. "anthropic" | "ollama" | "offline"
    "backend": "anthropic",
    "anthropic": {
        "model": "claude-opus-5-5",
        "effort": "high",  # low | medium | high | xhigh | max
        "server_web_search": True,  # Anthropic-hosted web_search/web_fetch tools
        "fallbacks": True,  # server-side refusal fallback (beta)
        "context_editing": True,  # API clears stale tool results in long sessions (beta)
        "max_tokens": 32000,
    },
    "ollama": {
        "host": "http://127.0.0.1:11434",
        "model": "qwen3:8b",
    },
    "groq": {
        # Free, no-card reasoning backend (Groq's free tier, or any OpenAI-compatible endpoint
        # pointed at via base_url). The API key itself comes from GROQ_API_KEY, never here.
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.1-8b-instant",
        "lean_tools": True,  # send a trimmed tool set: saves ~2k tokens/request on the free tier
    },
    "agent": {
        "max_steps": 40,  # model turns per user message before SEEK stops and reports
        "max_parallel_tasks": 4,
        "auto_recall_memories": 6,
        "subtask_depth": 2,
    },
    # Approval policy for risky actions: "ask" (every risky action), "auto" (never ask),
    # or "ask_external" (only actions on remote machines / accounts).
    "approvals": {"mode": "ask", "timeout_s": 300},
    "code": {"timeout_s": 120, "python": "python3"},
    "voice": {
        "tts": True, "rate": 1.02, "pitch": 0.9, "voice_name": "",
        # "neural" uses the free Microsoft Edge read-aloud voices via edge-tts: realistic, needs
        # network, no key. Default, because it's also the more reliable one on phones — it's a
        # plain <audio> file, not the notoriously flaky mobile-Safari/Android speechSynthesis
        # engine ("browser"), which is still available as a fallback and an offline option.
        "engine": "neural", "neural_voice": "en-GB-RyanNeural",
    },
    "ui": {"quality": "auto", "minimal": True},  # auto | high | low; minimal hides chat/panels, orb + mic only
    "search": {"provider": "duckduckgo"},  # duckduckgo | brave (needs BRAVE_API_KEY)
    # Who SEEK works for. Instructions are standing orders added to the system prompt verbatim.
    "owner": {"name": "", "instructions": ""},
}

_lock = threading.Lock()


def _deep_merge(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Settings:
    def __init__(self, path: Path):
        self.path = path
        self._data = deepcopy(DEFAULTS)
        if path.exists():
            try:
                self._data = _deep_merge(DEFAULTS, json.loads(path.read_text()))
            except Exception:
                pass
        env_backend = os.environ.get("SEEK_BACKEND")
        if env_backend:
            self._data["backend"] = env_backend

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self._data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def all(self) -> dict:
        return deepcopy(self._data)

    def update(self, patch: dict) -> dict:
        with _lock:
            self._data = _deep_merge(self._data, patch)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, indent=2))
        return self.all()


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "screens").mkdir(exist_ok=True)


def auth_token() -> str:
    """Return the local access token, creating it on first run (file mode 600)."""
    env = os.environ.get("SEEK_TOKEN")
    if env:
        return env
    ensure_dirs()
    p = DATA_DIR / "token"
    if not p.exists():
        p.write_text(secrets.token_urlsafe(24))
        os.chmod(p, 0o600)
    return p.read_text().strip()


ensure_dirs()
settings = Settings(DATA_DIR / "settings.json")
