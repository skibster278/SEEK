"""Backend registry. To add a provider: implement ``Backend`` and add it to ``BACKENDS``."""
from __future__ import annotations

from ..config import settings
from .anthropic_backend import AnthropicBackend
from .base import Backend, BackendError, TurnResult  # noqa: F401
from .groq_backend import GroqBackend
from .offline_backend import OfflineBackend
from .ollama_backend import OllamaBackend

BACKENDS: dict[str, type[Backend]] = {
    "anthropic": AnthropicBackend,
    "groq": GroqBackend,
    "ollama": OllamaBackend,
    "offline": OfflineBackend,
}


def get_backend(name: str | None = None) -> Backend:
    name = name or settings.get("backend", "anthropic")
    cls = BACKENDS.get(name)
    if not cls:
        raise ValueError(f"Unknown backend '{name}'. Available: {', '.join(BACKENDS)}")
    return cls()


def describe_backends() -> list[dict]:
    out = []
    for name, cls in BACKENDS.items():
        b = cls()
        ok, reason = b.status()
        out.append({"name": name, "model": b.model, "label": b.label, "available": ok, "status": reason,
                    "active": name == settings.get("backend")})
    return out
