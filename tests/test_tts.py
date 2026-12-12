"""Tests for the free TTS provider chain and the /api/tts, /api/state endpoints.

No real network call is made: edge_tts.Communicate and the Google HTTP call are both faked, so
these run offline and fast while still exercising the real provider-chain and fallback logic.
"""
import asyncio

import pytest
from fastapi.testclient import TestClient

from seek import tts
from seek.server import TOKEN, app

AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _reset():
    tts.reset_provider_cache()
    yield
    tts.reset_provider_cache()


class FakeCommunicate:
    last = None

    def __init__(self, text, voice, **kw):
        self.text, self.voice, self.kw = text, voice, kw
        FakeCommunicate.last = self

    async def stream(self):
        yield {"type": "WordBoundary", "offset": 0, "duration": 1}
        yield {"type": "audio", "data": f"EDGE:{self.voice}:{self.text}".encode()}


class DeadCommunicate:
    def __init__(self, *a, **k):
        pass

    async def stream(self):
        raise ConnectionError("edge websocket refused")
        yield  # pragma: no cover — makes this an async generator


def _fake_edge_module(cls):
    return type("M", (), {"Communicate": cls})


def _patch_google(monkeypatch, recorder=None):
    async def fake_google(text, voice, rate, pitch):
        if recorder is not None:
            recorder.append((text, voice))
        return b"GOOGLE-MP3"
    monkeypatch.setattr(tts, "_google", fake_google)


# ---- unit: prosody / chunking ------------------------------------------------
def test_prosody_translates_and_clamps():
    assert tts._prosody(1.0, 1.0) == ("+0%", "+0Hz")
    assert tts._prosody(1.1, 1.04) == ("+10%", "+2Hz")
    assert tts._prosody(5.0, -5.0) == ("+100%", "-50Hz")


def test_chunks_splits_on_word_boundaries_under_limit():
    text = "one two three four five six seven eight nine ten"
    parts = tts._chunks(text, 15)
    assert all(len(p) <= 15 for p in parts)
    assert " ".join(parts) == text


def test_lang_for_maps_voice_to_locale():
    assert tts._lang_for("en-GB-RyanNeural") == "en-GB"
    assert tts._lang_for("en-US-GuyNeural") == "en-US"
    assert tts._lang_for("google-en-GB") == "en-GB"


# ---- provider chain ----------------------------------------------------------
def test_edge_is_tried_first_for_an_edge_voice(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "edge_tts", _fake_edge_module(FakeCommunicate))
    _patch_google(monkeypatch)
    out = asyncio.run(tts.synthesize("Hello there", voice="en-GB-RyanNeural"))
    assert out == b"EDGE:en-GB-RyanNeural:Hello there"


def test_falls_back_to_google_when_edge_fails_and_disables_edge(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "edge_tts", _fake_edge_module(DeadCommunicate))
    calls = []
    _patch_google(monkeypatch, calls)
    out = asyncio.run(tts.synthesize("Fallback please", voice="en-GB-RyanNeural"))
    assert out == b"GOOGLE-MP3"
    assert calls == [("Fallback please", "en-GB-RyanNeural")]
    assert tts._edge_disabled is True  # a dead edge is not retried on the next turn

    # Second call: edge is now disabled, so it goes straight to google without importing edge again.
    out2 = asyncio.run(tts.synthesize("Again", voice="en-GB-RyanNeural"))
    assert out2 == b"GOOGLE-MP3"
    assert calls == [("Fallback please", "en-GB-RyanNeural"), ("Again", "en-GB-RyanNeural")]


def test_google_voice_skips_edge_entirely(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "edge_tts", _fake_edge_module(DeadCommunicate))
    calls = []
    _patch_google(monkeypatch, calls)
    out = asyncio.run(tts.synthesize("direct", voice="google-en-GB"))
    assert out == b"GOOGLE-MP3"
    assert tts._edge_disabled is False  # edge was never attempted, so it isn't marked dead


def test_empty_text_returns_empty_without_calling_providers(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("should not be called for empty text")
    monkeypatch.setattr(tts, "_google", boom)
    monkeypatch.setitem(__import__("sys").modules, "edge_tts", _fake_edge_module(DeadCommunicate))
    assert asyncio.run(tts.synthesize("   ")) == b""


def test_raises_when_all_providers_fail(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "edge_tts", _fake_edge_module(DeadCommunicate))

    async def dead_google(*a, **k):
        raise RuntimeError("google down too")
    monkeypatch.setattr(tts, "_google", dead_google)
    with pytest.raises(RuntimeError, match="all TTS providers failed"):
        asyncio.run(tts.synthesize("nope", voice="en-GB-RyanNeural"))


# ---- HTTP endpoints ----------------------------------------------------------
def test_tts_endpoint_streams_audio_mpeg(monkeypatch):
    async def fake_synth(text, voice=None, rate=1.0, pitch=1.0):
        return f"AUDIO:{voice}:{text}".encode()
    monkeypatch.setattr(tts, "synthesize", fake_synth)
    with TestClient(app) as client:
        r = client.post("/api/tts", json={"text": "Good morning.", "voice": "en-GB-ThomasNeural"}, headers=AUTH)
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.content == b"AUDIO:en-GB-ThomasNeural:Good morning."


def test_tts_endpoint_reports_total_failure_as_502(monkeypatch):
    async def dead(*a, **k):
        raise RuntimeError("all TTS providers failed — edge: boom; google: boom")
    monkeypatch.setattr(tts, "synthesize", dead)
    with TestClient(app) as client:
        r = client.post("/api/tts", json={"text": "hi"}, headers=AUTH)
    assert r.status_code == 502
    assert "providers failed" in r.json()["detail"]


def test_tts_endpoint_rejects_blank_text():
    with TestClient(app) as client:
        r = client.post("/api/tts", json={"text": "   "}, headers=AUTH)
    assert r.status_code == 400


def test_tts_endpoint_requires_auth():
    with TestClient(app) as client:
        r = client.post("/api/tts", json={"text": "hi"})
    assert r.status_code == 401


def test_state_lists_curated_voices_including_default():
    with TestClient(app) as client:
        r = client.get("/api/state", headers=AUTH)
    names = {v["name"] for v in r.json()["tts_voices"]}
    assert tts.DEFAULT_VOICE in names
