"""Tests for Web Push: VAPID key handling, subscription storage, the on_event hook, and the
/api/push/* HTTP endpoints. No real network call is made — pywebpush.webpush is mocked.
"""
import asyncio
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from seek import push
from seek.events import EventBus
from seek.server import TOKEN, app

AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _clean_subscriptions():
    for s in push.list_subscriptions():
        push.unsubscribe(s["endpoint"])
    yield
    for s in push.list_subscriptions():
        push.unsubscribe(s["endpoint"])


def test_vapid_key_is_generated_once_and_persists():
    key1 = push.public_key_b64()
    assert push.VAPID_PATH.exists()
    assert push.VAPID_PATH.stat().st_mode & 0o777 == 0o600
    key2 = push.public_key_b64()
    assert key1 == key2  # same key on disk, not regenerated


def test_subscribe_unsubscribe_and_list_roundtrip():
    push.subscribe("https://push.example/a", "p256dh-a", "auth-a")
    push.subscribe("https://push.example/b", "p256dh-b", "auth-b")
    subs = push.list_subscriptions()
    assert {s["endpoint"] for s in subs} == {"https://push.example/a", "https://push.example/b"}

    push.unsubscribe("https://push.example/a")
    subs = push.list_subscriptions()
    assert [s["endpoint"] for s in subs] == ["https://push.example/b"]


def test_subscribe_upserts_same_endpoint():
    push.subscribe("https://push.example/a", "old-p256dh", "old-auth")
    push.subscribe("https://push.example/a", "new-p256dh", "new-auth")
    subs = push.list_subscriptions()
    assert len(subs) == 1
    assert subs[0]["p256dh"] == "new-p256dh"
    assert subs[0]["auth"] == "new-auth"


def test_send_calls_webpush_for_each_subscription():
    push.subscribe("https://push.example/a", "p256dh-a", "auth-a")
    push.subscribe("https://push.example/b", "p256dh-b", "auth-b")
    with patch("seek.push.webpush") as mock_webpush:
        asyncio.run(push.send({"title": "SEEK needs your approval", "body": "run_shell: rm -rf /"}))
    assert mock_webpush.call_count == 2
    endpoints = {c.args[0]["endpoint"] for c in mock_webpush.call_args_list}
    assert endpoints == {"https://push.example/a", "https://push.example/b"}


def test_send_with_no_subscriptions_does_not_call_webpush():
    with patch("seek.push.webpush") as mock_webpush:
        asyncio.run(push.send({"title": "x", "body": "y"}))
    mock_webpush.assert_not_called()


def test_dead_subscription_is_removed_on_404_or_410():
    push.subscribe("https://push.example/dead", "p256dh", "auth")

    def _raise(*a, **k):
        resp = MagicMock(status_code=410)
        raise push.WebPushException("gone", response=resp)

    with patch("seek.push.webpush", side_effect=_raise):
        asyncio.run(push.send({"title": "x", "body": "y"}))
    assert push.list_subscriptions() == []


def test_non_terminal_push_failure_keeps_the_subscription():
    push.subscribe("https://push.example/flaky", "p256dh", "auth")

    def _raise(*a, **k):
        resp = MagicMock(status_code=500)
        raise push.WebPushException("server error", response=resp)

    with patch("seek.push.webpush", side_effect=_raise):
        asyncio.run(push.send({"title": "x", "body": "y"}))
    assert len(push.list_subscriptions()) == 1


def test_install_wires_approval_request_events_to_send():
    test_bus = EventBus()
    with patch("seek.push.bus", test_bus):
        push.install()
        with patch("seek.push.asyncio.get_running_loop") as mock_loop:
            created = {}

            def _create_task(coro):
                created["coro"] = coro
                coro.close()  # avoid an "never awaited" warning; we only check it was scheduled
                return MagicMock()

            mock_loop.return_value.create_task.side_effect = _create_task
            test_bus.publish("approval.request", "t1", request={"id": "a1", "tool": "run_shell", "summary": "rm -rf /"})
            assert "coro" in created

            created.clear()
            test_bus.publish("tool.start", "t1", tool="run_shell")
            assert "coro" not in created  # only approval.request triggers a push


def test_on_event_hook_failure_does_not_break_publish():
    test_bus = EventBus()
    test_bus.on_event.append(lambda event: (_ for _ in ()).throw(RuntimeError("boom")))
    event = test_bus.publish("notice", None, message="still works")
    assert event["type"] == "notice"


def test_vapid_public_key_endpoint():
    with TestClient(app) as client:
        r = client.get("/api/push/vapid-public-key", headers=AUTH)
    assert r.status_code == 200
    assert isinstance(r.json()["key"], str) and len(r.json()["key"]) > 0


def test_push_subscribe_endpoint_requires_a_complete_subscription():
    with TestClient(app) as client:
        r = client.post("/api/push/subscribe", headers=AUTH, json={"subscription": {"endpoint": "https://x"}})
    assert r.status_code == 400


def test_push_subscribe_and_unsubscribe_endpoints():
    body = {"subscription": {"endpoint": "https://push.example/c", "keys": {"p256dh": "p", "auth": "a"}}}
    with TestClient(app) as client:
        r = client.post("/api/push/subscribe", headers=AUTH, json=body)
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert any(s["endpoint"] == "https://push.example/c" for s in push.list_subscriptions())

        r = client.post("/api/push/unsubscribe", headers=AUTH, json={"endpoint": "https://push.example/c"})
        assert r.status_code == 200 and r.json() == {"ok": True}
    assert all(s["endpoint"] != "https://push.example/c" for s in push.list_subscriptions())


def test_push_endpoints_require_auth():
    with TestClient(app) as client:
        r = client.get("/api/push/vapid-public-key")
    assert r.status_code == 401
