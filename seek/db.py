"""SQLite persistence for tasks, conversation history, activity, memory, machines and audits."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .config import DATA_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL,          -- idle | running | waiting_approval | done | error | stopped
    parent_id TEXT,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    plan TEXT DEFAULT '[]',
    usage TEXT DEFAULT '{}',
    backend TEXT DEFAULT '',
    rating INTEGER DEFAULT 0       -- -1 / 0 / +1 user feedback (feeds the training export)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,         -- JSON list of content blocks (canonical SEEK format)
    model TEXT DEFAULT '',
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id, id);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    type TEXT NOT NULL,
    data TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, id);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'fact',   -- fact | preference | project | skill | person | note
    content TEXT NOT NULL,
    tags TEXT DEFAULT '',
    importance INTEGER DEFAULT 3,        -- 1..5
    source TEXT DEFAULT 'user',          -- user | seek
    uses INTEGER DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(content, tags, content='memories', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, content, tags) VALUES (new.id, new.content, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content, tags) VALUES('delete', old.id, old.content, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content, tags) VALUES('delete', old.id, old.content, old.tags);
  INSERT INTO memories_fts(rowid, content, tags) VALUES (new.id, new.content, new.tags);
END;
CREATE TABLE IF NOT EXISTS machines (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,            -- browser | desktop
    config TEXT NOT NULL,          -- JSON (transport, host, cdp url ... never passwords)
    permissions TEXT NOT NULL,     -- JSON {enabled, allow_shell, allow_gui, allow_browser, require_approval, allowed_domains}
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    tool TEXT NOT NULL,
    args TEXT NOT NULL,
    outcome TEXT NOT NULL,         -- ok | error | denied | interrupted
    detail TEXT DEFAULT '',
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS eval_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suite TEXT NOT NULL,
    backend TEXT NOT NULL,
    model TEXT NOT NULL,
    score REAL NOT NULL,
    passed INTEGER NOT NULL,
    total INTEGER NOT NULL,
    details TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint TEXT NOT NULL UNIQUE,  -- the browser push service URL; identifies the subscription
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    created REAL NOT NULL
);
"""


class DB:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, tuple(params))

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    # ---- helpers -------------------------------------------------------
    def log_event(self, task_id: str | None, type_: str, data: dict) -> int:
        cur = self.execute(
            "INSERT INTO events(task_id, type, data, created) VALUES (?,?,?,?)",
            (task_id, type_, json.dumps(data, default=str), time.time()),
        )
        return cur.lastrowid

    def audit(self, task_id: str | None, tool: str, args: dict, outcome: str, detail: str = "") -> None:
        self.execute(
            "INSERT INTO audit(task_id, tool, args, outcome, detail, created) VALUES (?,?,?,?,?,?)",
            (task_id, tool, json.dumps(args, default=str)[:4000], outcome, detail[:4000], time.time()),
        )


_db: DB | None = None


def get_db() -> DB:
    global _db
    if _db is None:
        _db = DB(DATA_DIR / "seek.db")
    return _db


def set_db(db: DB) -> None:
    """Used by tests to point SEEK at a temporary database."""
    global _db
    _db = db
