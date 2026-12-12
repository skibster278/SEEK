"""Tests for the free neural TTS helper and the /api/tts, /api/state endpoints.

No real network call is made: edge_tts.Communicate is replaced with a fake that
records what it was asked to say, so these run offline and fast.
"""
from fastapi.testclient import TestClient

from seek import tts
from seek.server import TOKEN, app

AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeCommunicate:
    last = None  # last instance constructed, for assertions

    def __init__(self, text, voice, **kw):
        self.text, self.voice, self.kw = text, voice, kw
        FakeCommunicate.last = self

    async def stream(self):
        yield {"type": "WordBoundary", "offset": 0, "duration": 1}
        yield {"type": "audio", "data": f"MP3:{self.voice}:{self.text}".encode()}


class ExplodingCommunicate:
    def __init__(self, *a, **k):
        raise AssertionError("Communicate should not be constructed for empty text")


def test_synthesize_uses_default_british_voice_and_blank_prosody(monkeypatch):
    monkeypatch.setattr(tts, "edge_tts", type("M", (), {"Communicate": FakeCommunicate}))
    import asyncio

    data = asyncio.run(tts.synthesize("Hello there"))
    assert data == b"MP3:en-GB-RyanNeural:Hello there"
    assert FakeCommunicate.last.kw == {"rate": "+0%", "pitch": "+0Hz"}


def test_synthesize_passes_through_custom_voice_and_translates_prosody(monkeypatch):
    monkeypatch.setattr(tts, "edge_tts", type("M", (), {"Communicate": FakeCommunicate}))
    import asyncio

    data = asyncio.run(tts.synthesize("Hi", voice="en-US-GuyNeural", rate=1.1, pitch=1.04))
    assert data == b"MP3:en-US-GuyNeural:Hi"
    assert FakeCommunicate.last.kw == {"rate": "+10%", "pitch": "+2Hz"}


def test_synthesize_clamps_extreme_prosody(monkeypatch):
    monkeypatch.setattr(tts, "edge_tts", type("M", (), {"Communicate": FakeCommunicate}))
    import asyncio

    asyncio.run(tts.synthesize("Hi", rate=5.0, pitch=-5.0))
    assert FakeCommunicate.last.kw == {"rate": "+100%", "pitch": "-50Hz"}


def test_synthesize_empty_text_never_calls_edge_tts(monkeypatch):
    monkeypatch.setattr(tts, "edge_tts", type("M", (), {"Communicate": ExplodingCommunicate}))
    import asyncio

    assert asyncio.run(tts.synthesize("   ")) == b""


def test_tts_endpoint_streams_audio_mpeg(monkeypatch):
    monkeypatch.setattr(tts, "edge_tts", type("M", (), {"Communicate": FakeCommunicate}))
    with TestClient(app) as client:
        r = client.post("/api/tts", json={"text": "Good morning.", "voice": "en-GB-ThomasNeural"}, headers=AUTH)
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.content == b"MP3:en-GB-ThomasNeural:Good morning."


def test_tts_endpoint_rejects_blank_text(monkeypatch):
    monkeypatch.setattr(tts, "edge_tts", type("M", (), {"Communicate": FakeCommunicate}))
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
