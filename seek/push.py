"""Web Push notifications for approval requests, so SEEK can reach you on your phone.

This is standard Web Push (RFC 8030) with VAPID, the same mechanism any installable web app
uses — no Apple/Google account or paid service involved. A keypair is generated once and kept in
``<data_dir>/vapid_private.pem``; the browser's PushManager.subscribe() call is authenticated with
its public half. Subscriptions (one per browser/device that opted in) live in the
``push_subscriptions`` table; sending is "best effort": a dead subscription (the push service
returns 404/410) is removed, any other failure is swallowed so a flaky network never affects the
agent loop that triggered the notification.

Push requires a secure context (HTTPS, or ``localhost`` on the same machine). To get real
notifications on your phone, SEEK must be reachable over HTTPS from it — see
docs/MACHINES.md#phone-pwa.
"""
from __future__ import annotations

import asyncio
import json
import time

from py_vapid import Vapid02 as Vapid
from pywebpush import WebPushException, webpush

from .config import DATA_DIR
from .db import get_db
from .events import bus

VAPID_PATH = DATA_DIR / "vapid_private.pem"
VAPID_CLAIMS_SUB = "mailto:seek-push@localhost"  # a fixed, non-identifying contact per the VAPID spec


def _vapid() -> Vapid:
    """The server's push identity key, generated once and kept on disk (mode 600, like the vault key)."""
    if not VAPID_PATH.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        v = Vapid()
        v.generate_keys()
        v.save_key(str(VAPID_PATH))
        VAPID_PATH.chmod(0o600)
    return Vapid.from_file(str(VAPID_PATH))


def public_key_b64() -> str:
    """The VAPID public key, base64url-encoded, for PushManager.subscribe({applicationServerKey})."""
    import base64

    from cryptography.hazmat.primitives import serialization

    raw = _vapid().public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def subscribe(endpoint: str, p256dh: str, auth: str) -> None:
    get_db().execute(
        "INSERT INTO push_subscriptions(endpoint, p256dh, auth, created) VALUES (?,?,?,?) "
        "ON CONFLICT(endpoint) DO UPDATE SET p256dh = excluded.p256dh, auth = excluded.auth",
        (endpoint, p256dh, auth, time.time()))


def unsubscribe(endpoint: str) -> None:
    get_db().execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))


def list_subscriptions() -> list[dict]:
    return get_db().query("SELECT * FROM push_subscriptions ORDER BY created DESC")


def _send_one(sub: dict, payload: dict) -> None:
    subscription_info = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}
    try:
        webpush(subscription_info, data=json.dumps(payload), vapid_private_key=_vapid(),
               vapid_claims={"sub": VAPID_CLAIMS_SUB}, ttl=300)
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        if status in (404, 410):  # the browser/OS discarded this subscription; stop trying it
            unsubscribe(sub["endpoint"])
        # Any other failure (offline phone, push service hiccup) is not SEEK's problem to crash over.


async def send(payload: dict) -> None:
    subs = list_subscriptions()
    if subs:
        await asyncio.gather(*(asyncio.to_thread(_send_one, s, payload) for s in subs), return_exceptions=True)


def _on_approval_request(event: dict) -> None:
    req = event.get("request") or {}
    payload = {
        "title": "SEEK needs your approval",
        "body": f"{req.get('tool', 'An action')}: {(req.get('summary') or '')[:120]}",
        "tag": f"approval-{req.get('id', '')}",  # replaces any earlier notification for the same request
        "url": "/#approvals",
    }
    try:
        asyncio.get_running_loop().create_task(send(payload))
    except RuntimeError:
        pass  # no running loop (e.g. called outside the server); nothing to notify


def install() -> None:
    """Call once at server startup: push an approval notification whenever one is requested."""
    bus.on_event.append(lambda event: _on_approval_request(event) if event.get("type") == "approval.request" else None)
