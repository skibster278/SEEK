"""Free, realistic text-to-speech via Microsoft Edge's "Read aloud" service.

Uses the `edge-tts` library: the same neural voices behind Edge's built-in "Read
aloud" feature, reached over a public endpoint with no account, key or cost.
Default is a realistic British-English male voice (en-GB-RyanNeural); any
edge-tts voice name works. This is a plain speak(text) -> mp3 bytes helper —
nothing is persisted, and it never touches an Anthropic/Groq key.
"""
from __future__ import annotations

import edge_tts

DEFAULT_VOICE = "en-GB-RyanNeural"

# A short, curated list of realistic English neural voices (edge-tts has hundreds;
# these are the ones worth surfacing in Settings).
VOICES = [
    {"name": "en-GB-RyanNeural", "label": "Ryan — British male"},
    {"name": "en-GB-ThomasNeural", "label": "Thomas — British male"},
    {"name": "en-GB-SoniaNeural", "label": "Sonia — British female"},
    {"name": "en-GB-LibbyNeural", "label": "Libby — British female"},
    {"name": "en-US-GuyNeural", "label": "Guy — American male"},
    {"name": "en-US-AriaNeural", "label": "Aria — American female"},
    {"name": "en-AU-WilliamNeural", "label": "William — Australian male"},
    {"name": "en-IE-ConnorNeural", "label": "Connor — Irish male"},
]


def _prosody(rate: float, pitch: float) -> tuple[str, str]:
    """SEEK's rate/pitch are multipliers (Web Speech API style); edge-tts wants
    signed percent/Hz offsets, so translate and clamp to a sane range."""
    rate_pct = max(-50, min(100, round((rate - 1) * 100)))
    pitch_hz = max(-50, min(50, round((pitch - 1) * 50)))
    return f"{'+' if rate_pct >= 0 else ''}{rate_pct}%", f"{'+' if pitch_hz >= 0 else ''}{pitch_hz}Hz"


async def synthesize(text: str, voice: str | None = None, rate: float = 1.0, pitch: float = 1.0) -> bytes:
    """Return MP3 bytes of `text` spoken by `voice` (default a British male voice)."""
    text = text.strip()
    if not text:
        return b""
    rate_s, pitch_s = _prosody(rate, pitch)
    communicate = edge_tts.Communicate(text, voice or DEFAULT_VOICE, rate=rate_s, pitch=pitch_s)
    chunks = bytearray()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            chunks += chunk["data"]
    return bytes(chunks)
