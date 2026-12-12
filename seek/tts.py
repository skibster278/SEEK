"""Free text-to-speech with a provider chain, so SEEK speaks even when one service is down.

Providers, best-quality first:
  1. edge  — Microsoft Edge's "read aloud" neural voices (British male en-GB-RyanNeural by
     default). Best quality, but reaches speech.platform.bing.com over a WebSocket, which some
     hosts and proxies block and which Microsoft occasionally rejects outright — so it can fail,
     and when it does it tends to fail for the whole process, not just one request.
  2. google — Google Translate's TTS endpoint over plain HTTPS. Lower quality, and a British
     *accent* rather than a distinct male voice, but very reliable and works through ordinary
     HTTP(S) that basically every host allows. Verified to return real audio.

``synthesize()`` tries them in order and returns the first that yields audio. If edge fails once,
it's skipped for the rest of the process so later turns don't each eat its timeout — the server
restarts often enough (and redeploys) that it gets retried naturally. No API key, no account.
"""
from __future__ import annotations

import asyncio

import httpx2 as httpx

DEFAULT_VOICE = "en-GB-RyanNeural"

# Curated voices surfaced in Settings. The "provider" column says who actually speaks it; the
# edge voices automatically fall back to Google's British accent if edge can't be reached.
VOICES = [
    {"name": "en-GB-RyanNeural", "label": "Ryan — British male"},
    {"name": "en-GB-ThomasNeural", "label": "Thomas — British male"},
    {"name": "en-GB-SoniaNeural", "label": "Sonia — British female"},
    {"name": "en-GB-LibbyNeural", "label": "Libby — British female"},
    {"name": "en-US-GuyNeural", "label": "Guy — American male"},
    {"name": "en-US-AriaNeural", "label": "Aria — American female"},
    {"name": "en-AU-WilliamNeural", "label": "William — Australian male"},
    {"name": "google-en-GB", "label": "Google — British accent (always works)"},
]

_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
       "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
_GTTS_MAX = 200  # Google's TTS endpoint rejects longer single requests

_edge_disabled = False  # set True after edge fails once, so we stop paying its timeout every turn


def reset_provider_cache() -> None:
    """Re-enable every provider (used by tests, and if someone wants a manual retry)."""
    global _edge_disabled
    _edge_disabled = False


def _prosody(rate: float, pitch: float) -> tuple[str, str]:
    """SEEK's rate/pitch are Web-Speech-style multipliers; edge wants signed percent/Hz offsets."""
    rate_pct = max(-50, min(100, round((rate - 1) * 100)))
    pitch_hz = max(-50, min(50, round((pitch - 1) * 50)))
    return f"{'+' if rate_pct >= 0 else ''}{rate_pct}%", f"{'+' if pitch_hz >= 0 else ''}{pitch_hz}Hz"


def _chunks(text: str, limit: int) -> list[str]:
    """Split text into <=limit-char pieces on word boundaries (Google's per-request cap)."""
    words, out, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > limit and cur:
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        out.append(cur)
    return out or [text[:limit]]


def _lang_for(voice: str) -> str:
    v = (voice or "").lower()
    if v.startswith("en-gb") or "google-en-gb" in v:
        return "en-GB"
    if v.startswith("en-au"):
        return "en"
    if v.startswith("en-us") or "google-en-us" in v:
        return "en-US"
    return "en-GB"


async def _edge(text: str, voice: str, rate: float, pitch: float) -> bytes:
    import edge_tts

    rate_s, pitch_s = _prosody(rate, pitch)
    comm = edge_tts.Communicate(text, voice, rate=rate_s, pitch=pitch_s)
    chunks = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            chunks += chunk["data"]
    if not chunks:
        raise RuntimeError("edge-tts returned no audio")
    return bytes(chunks)


async def _google(text: str, voice: str, rate: float, pitch: float) -> bytes:
    lang = _lang_for(voice)
    parts = _chunks(text, _GTTS_MAX)
    out = bytearray()
    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=6), headers={"User-Agent": _UA}) as c:
        async def one(i: int, part: str) -> bytes:
            r = await c.get("https://translate.google.com/translate_tts", params={
                "ie": "UTF-8", "q": part, "tl": lang, "client": "tw-ob",
                "idx": i, "total": len(parts), "textlen": len(part),
            })
            r.raise_for_status()
            return r.content
        # fetched in parallel (order preserved by gather): a long reply no longer pays per-chunk latency
        for piece in await asyncio.gather(*(one(i, p) for i, p in enumerate(parts))):
            out += piece
    if not out:
        raise RuntimeError("google tts returned no audio")
    return bytes(out)


async def synthesize(text: str, voice: str | None = None, rate: float = 1.0, pitch: float = 1.0) -> bytes:
    """Return MP3 bytes of `text`, trying each provider until one speaks."""
    global _edge_disabled
    text = text.strip()
    if not text:
        return b""
    voice = voice or DEFAULT_VOICE

    order: list[tuple[str, callable]] = []
    if voice.startswith("google-"):
        order.append(("google", _google))
    else:
        if not _edge_disabled:
            order.append(("edge", _edge))
        order.append(("google", _google))

    errors = []
    for name, fn in order:
        try:
            audio = await asyncio.wait_for(fn(text, voice, rate, pitch), timeout=(6 if name == "edge" else 22))
            if audio:
                return audio
            errors.append(f"{name}: empty")
        except Exception as e:  # noqa: BLE001 — any failure just moves to the next provider
            errors.append(f"{name}: {type(e).__name__}: {e}")
            if name == "edge":
                _edge_disabled = True  # a dead WebSocket stays dead for this process; stop retrying it
    raise RuntimeError("all TTS providers failed — " + "; ".join(errors))
