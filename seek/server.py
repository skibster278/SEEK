"""SEEK HTTP + WebSocket server."""
from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, push
from .agent.approvals import approvals
from .agent.loop import Agent, load_history
from .agent.tasks import tasks
from .config import PLUGINS_DIR, WEB_DIR, WORKSPACE_DIR, auth_token, settings
from .db import get_db
from .events import bus
from .machines.manager import machines
from .memory import memory
from .models import describe_backends, get_backend
from .tools import registry
from .vault import vault

TOKEN = auth_token()


def _recover_after_crash() -> None:
    """Tasks that were running when SEEK last stopped: mark stopped and repair their history."""
    for t in get_db().query("SELECT id FROM tasks WHERE status IN ('running','waiting')"):
        Agent(t["id"], get_backend("offline")).repair()
        get_db().execute("UPDATE tasks SET status = 'stopped' WHERE id = ?", (t["id"],))


@asynccontextmanager
async def lifespan(app: FastAPI):
    registry.load_plugins(PLUGINS_DIR)
    machines.seed_defaults()
    _recover_after_crash()
    push.install()
    yield
    await tasks.stop_all()
    await machines.close_all()


app = FastAPI(title="SEEK", version=__version__, lifespan=lifespan)


def _authorized(request_token: str | None) -> bool:
    return bool(request_token) and secrets.compare_digest(request_token, TOKEN)


@app.middleware("http")
async def auth(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or request.query_params.get("token")
        if not _authorized(tok):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await call_next(request)


# ---- state -----------------------------------------------------------------
@app.get("/api/state")
async def state():
    from .tts import VOICES

    backends = await asyncio.to_thread(describe_backends)
    return {
        "version": __version__,
        "settings": settings.all(),
        "backends": backends,
        "tts_voices": VOICES,
        "tasks": tasks.list(),
        "machines": machines.list(),
        "tools": tools_list(),
        "plugin_errors": registry.plugin_errors,
        "vault": vault.list(),
        "approvals": list(approvals.pending.values()),
        "memory_count": get_db().one("SELECT COUNT(*) n FROM memories")["n"],
        "workspace": str(WORKSPACE_DIR),
    }


@app.get("/api/settings")
async def get_settings():
    return settings.all()


@app.patch("/api/settings")
async def patch_settings(patch: dict = Body(...)):
    return settings.update(patch)


# ---- tasks -----------------------------------------------------------------
@app.get("/api/tasks")
async def list_tasks():
    return tasks.list()


@app.post("/api/tasks")
async def create_task(body: dict = Body(default={})):
    return tasks.create(body.get("title") or "New task")


@app.get("/api/tasks/{tid}")
async def get_task(tid: str):
    t = tasks.get(tid)
    if not t:
        raise HTTPException(404)
    events = get_db().query("SELECT id, type, data, created FROM events WHERE task_id = ? ORDER BY id", (tid,))
    for e in events:
        e.update(json.loads(e.pop("data")))
    return {"task": t, "events": events, "running": tid in tasks.running}


@app.patch("/api/tasks/{tid}")
async def patch_task(tid: str, body: dict = Body(...)):
    if "title" in body:
        tasks.rename(tid, body["title"])
    if "rating" in body:
        tasks.rate(tid, int(body["rating"]))
    return tasks.get(tid)


@app.delete("/api/tasks/{tid}")
async def delete_task(tid: str):
    await tasks.delete(tid)
    return {"ok": True}


@app.post("/api/tasks/{tid}/message")
async def send_message(tid: str, body: dict = Body(...)):
    text = (body.get("text") or "").strip()
    images = []
    for rel in body.get("attachments", []):
        p = (WORKSPACE_DIR / rel).resolve()
        if not p.is_relative_to(WORKSPACE_DIR) or not p.is_file():
            continue
        mt = mimetypes.guess_type(p.name)[0] or ""
        if mt in ("image/png", "image/jpeg", "image/gif", "image/webp"):
            text += f"\n\n[Attached image: {rel} — use read_file for follow-up inspection]"
            images.append({"type": "image", "source": {"type": "base64", "media_type": mt,
                                                         "data": base64.standard_b64encode(p.read_bytes()).decode()}})
        else:
            text += f"\n\n[Attached file: {rel} — use read_file to inspect it]"
    if not text and not images:
        raise HTTPException(400, "empty message")
    try:
        status = await tasks.send(tid, text, images)
    except KeyError:
        raise HTTPException(404)
    return {"status": status}


@app.post("/api/tasks/{tid}/stop")
async def stop_task(tid: str):
    return {"stopped": await tasks.stop(tid)}


@app.post("/api/stop_all")
async def stop_all():
    n = await tasks.stop_all()
    for m in machines.list():
        machines.stop_live(m["id"])
    return {"stopped": n}


@app.get("/api/tasks/{tid}/history")
async def history(tid: str):
    return load_history(tid)


@app.post("/api/approvals/{aid}")
async def resolve_approval(aid: str, body: dict = Body(...)):
    ok = approvals.resolve(aid, bool(body.get("approved")), body.get("scope", "once"), body.get("note", ""))
    if not ok:
        raise HTTPException(404, "approval not pending")
    return {"ok": True}


# ---- memory ----------------------------------------------------------------
@app.get("/api/memory")
async def list_memory(q: str = ""):
    return memory.search(q, 50) if q else memory.list()


@app.post("/api/memory")
async def add_memory(body: dict = Body(...)):
    m = memory.add(body["content"], body.get("kind", "fact"), body.get("tags", ""), int(body.get("importance", 3)))
    bus.publish("memory.changed", None, memory=m)
    return m


@app.patch("/api/memory/{mid}")
async def patch_memory(mid: int, body: dict = Body(...)):
    m = memory.update(mid, **body)
    if not m:
        raise HTTPException(404)
    bus.publish("memory.changed", None, memory=m)
    return m


@app.delete("/api/memory/{mid}")
async def delete_memory(mid: int):
    ok = memory.delete(mid)
    bus.publish("memory.changed", None, deleted=mid)
    return {"ok": ok}


# ---- machines --------------------------------------------------------------
@app.get("/api/machines")
async def list_machines():
    return machines.list()


@app.post("/api/machines")
async def create_machine(body: dict = Body(...)):
    try:
        return machines.create(body["name"], body["kind"], body.get("config", {}), body.get("permissions"))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))


@app.patch("/api/machines/{mid}")
async def patch_machine(mid: str, body: dict = Body(...)):
    m = await machines.update(mid, body.get("name"), body.get("config"), body.get("permissions"))
    if not m:
        raise HTTPException(404)
    bus.publish("machine.updated", None, machine=m)
    return m


@app.delete("/api/machines/{mid}")
async def delete_machine(mid: str):
    return {"ok": await machines.delete(mid)}


@app.post("/api/machines/{mid}/connect")
async def connect_machine(mid: str):
    try:
        machines.check(mid, "gui")
        async with machines.lock(mid):
            await machines.session(mid)
            await machines.capture(mid)
    except Exception as e:
        raise HTTPException(400, f"{type(e).__name__}: {e}")
    return machines.get(mid)


@app.post("/api/machines/{mid}/disconnect")
async def disconnect_machine(mid: str):
    await machines.disconnect(mid)
    return machines.get(mid)


@app.post("/api/machines/{mid}/live")
async def live(mid: str, body: dict = Body(...)):
    if body.get("on"):
        try:
            machines.check(mid, "gui")
        except PermissionError as e:
            raise HTTPException(400, str(e))
        machines.start_live(mid, float(body.get("fps", 1.5)))
    else:
        machines.stop_live(mid)
    return machines.get(mid)


@app.post("/api/machines/{mid}/input")
async def user_input(mid: str, body: dict = Body(...)):
    """The user takes control: direct input on the live screen (logged, no approval needed)."""
    try:
        m = machines.check(mid, "gui")
        async with machines.lock(mid):
            s = await machines.session(mid)
            a = body.get("action")
            if a == "click":
                if m["kind"] == "browser":
                    await s.click(body["x"], body["y"], button=body.get("button", "left"))
                else:
                    await s.click(body["x"], body["y"], body.get("button", "left"))
            elif a == "type":
                await s.type(body["text"])
            elif a == "key":
                await s.key(body["keys"])
            elif a == "scroll":
                if m["kind"] == "browser":
                    await s.scroll(int(body.get("dy", 400)), body.get("x", 640), body.get("y", 400))
                else:
                    await s.scroll(body.get("x", 640), body.get("y", 400), int(body.get("dy", 3)))
            elif a == "goto" and m["kind"] == "browser":
                await s.goto(body["url"])
            else:
                raise HTTPException(400, "unknown action")
            get_db().audit(None, f"user:{a}", body, "ok")
            await machines.capture(mid)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"{type(e).__name__}: {e}")
    return {"ok": True}


# ---- vault -----------------------------------------------------------------
@app.get("/api/vault")
async def list_vault():
    return vault.list()


@app.post("/api/vault")
async def set_secret(body: dict = Body(...)):
    if not body.get("name") or not body.get("value"):
        raise HTTPException(400, "name and value required")
    vault.set(body["name"], body["value"], body.get("description", ""), body.get("machines") or [])
    return vault.list()


@app.delete("/api/vault/{name}")
async def delete_secret(name: str):
    vault.delete(name)
    return vault.list()


# ---- push notifications (approval requests, on your phone) -----------------
@app.get("/api/push/vapid-public-key")
async def push_public_key():
    return {"key": push.public_key_b64()}


@app.post("/api/push/subscribe")
async def push_subscribe(body: dict = Body(...)):
    sub = body.get("subscription") or {}
    keys = sub.get("keys") or {}
    if not sub.get("endpoint") or not keys.get("p256dh") or not keys.get("auth"):
        raise HTTPException(400, "a complete PushSubscription is required")
    push.subscribe(sub["endpoint"], keys["p256dh"], keys["auth"])
    return {"ok": True}


@app.post("/api/push/unsubscribe")
async def push_unsubscribe(body: dict = Body(...)):
    if body.get("endpoint"):
        push.unsubscribe(body["endpoint"])
    return {"ok": True}


# ---- tools -----------------------------------------------------------------
def tools_list() -> list[dict]:
    return [{"name": t.name, "description": t.description, "risk": t.risk, "category": t.category,
             "source": t.source, "enabled": t.enabled} for t in registry.all()]


@app.get("/api/tools")
async def get_tools():
    return tools_list()


@app.post("/api/tools/reload")
async def reload_tools():
    report = registry.load_plugins(PLUGINS_DIR)
    bus.publish("tools.changed", None, tools=tools_list())
    return report


@app.patch("/api/tools/{name}")
async def toggle_tool(name: str, body: dict = Body(...)):
    if not registry.set_enabled(name, bool(body.get("enabled"))):
        raise HTTPException(404)
    return tools_list()


# ---- files -----------------------------------------------------------------
@app.post("/api/upload")
async def upload(body: dict = Body(...)):
    name = Path(body["name"]).name
    if not name or name in (".", ".."):
        raise HTTPException(400, "bad name")
    dest = WORKSPACE_DIR / "uploads" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(base64.b64decode(body["data"].split(",")[-1]))
    return {"path": str(dest.relative_to(WORKSPACE_DIR)), "size": dest.stat().st_size}


@app.get("/api/files/{path:path}")
async def get_file(path: str):
    p = (WORKSPACE_DIR / path).resolve()
    if not p.is_relative_to(WORKSPACE_DIR.resolve()) or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


# ---- voice -------------------------------------------------------------------
@app.post("/api/tts")
async def tts(body: dict = Body(...)):
    from .tts import synthesize

    text = (body.get("text") or "").strip()[:2000]
    if not text:
        raise HTTPException(400, "text required")
    try:
        audio = await synthesize(text, voice=body.get("voice"), rate=float(body.get("rate", 1.0)),
                                 pitch=float(body.get("pitch", 1.0)))
    except Exception as e:
        raise HTTPException(502, f"TTS failed: {e}")
    return Response(content=audio, media_type="audio/mpeg")


# ---- evals & learning --------------------------------------------------------
@app.get("/api/evals")
async def eval_runs():
    rows = get_db().query("SELECT id, suite, backend, model, score, passed, total, created FROM eval_runs ORDER BY id DESC LIMIT 50")
    return rows


@app.get("/api/evals/{rid}")
async def eval_run(rid: int):
    r = get_db().one("SELECT * FROM eval_runs WHERE id = ?", (rid,))
    if not r:
        raise HTTPException(404)
    r["details"] = json.loads(r["details"])
    return r


@app.post("/api/evals/run")
async def run_eval(body: dict = Body(default={})):
    from .evals.runner import run_suite

    suite = body.get("suite", "core")

    async def go():
        try:
            res = await run_suite(suite, body.get("backend"))
            bus.publish("notice", None, level="info", text=f"Eval '{suite}': {res['passed']}/{res['total']} passed ({res['score']:.0%}).")
        except Exception as e:
            bus.publish("notice", None, level="error", text=f"Eval failed: {e}")
        bus.publish("evals.changed", None)

    asyncio.create_task(go())
    return {"started": suite}


@app.get("/api/export/trajectories")
async def export_trajectories(min_rating: int = 0):
    from .learning.export import export_jsonl

    return PlainTextResponse(export_jsonl(min_rating), media_type="application/x-ndjson",
                             headers={"Content-Disposition": f"attachment; filename=seek-trajectories-{int(time.time())}.jsonl"})


@app.get("/api/audit")
async def audit(limit: int = 200):
    return get_db().query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))


# ---- websocket ---------------------------------------------------------------
@app.websocket("/ws")
async def ws(websocket: WebSocket):
    if not _authorized(websocket.query_params.get("token")):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    q = bus.subscribe()
    try:
        await websocket.send_json({"type": "hello", "version": __version__,
                                   "running": list(tasks.running), "approvals": list(approvals.pending.values())})

        async def pump():
            while True:
                ev = await q.get()
                await websocket.send_text(json.dumps(ev, default=str))

        async def recv():
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_text('{"type":"pong"}')

        done, pending = await asyncio.wait([asyncio.create_task(pump()), asyncio.create_task(recv())],
                                           return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        bus.unsubscribe(q)


# ---- static UI ---------------------------------------------------------------
@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
async def favicon():
    return Response(status_code=204)


app.mount("/", StaticFiles(directory=WEB_DIR), name="web")
