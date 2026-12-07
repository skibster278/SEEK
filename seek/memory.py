"""Long-term memory: editable facts, preferences, project notes and learned skills.

Retrieval is SQLite FTS5 (BM25) blended with importance and recency. It is fully local,
needs no embedding model, and every entry is human-readable and editable from the UI.
The ``Retriever`` hook lets you swap in vector search later without touching callers.
"""
from __future__ import annotations

import math
import re
import time
from typing import Any

from .db import get_db

KINDS = {"fact", "preference", "project", "skill", "person", "note"}
_WORD = re.compile(r"[A-Za-z0-9_\-']{2,}")
_STOP = {
    "the", "and", "for", "with", "that", "this", "you", "are", "was", "what", "how", "can", "please",
    "from", "about", "into", "have", "has", "not", "but", "its", "our", "your", "will", "would",
    "should", "could", "there", "their", "them", "then", "than", "who", "why", "when", "where",
}


def _fts_query(text: str) -> str:
    words = [w.lower().strip("'") for w in _WORD.findall(text)]
    words = [w for w in words if w not in _STOP][:24]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


class MemoryStore:
    def add(self, content: str, kind: str = "fact", tags: str = "", importance: int = 3, source: str = "user") -> dict:
        kind = kind if kind in KINDS else "note"
        importance = max(1, min(5, int(importance)))
        now = time.time()
        db = get_db()
        # Avoid exact duplicates; bump importance instead.
        dup = db.one("SELECT * FROM memories WHERE content = ?", (content.strip(),))
        if dup:
            db.execute("UPDATE memories SET importance = MAX(importance, ?), updated = ? WHERE id = ?",
                       (importance, now, dup["id"]))
            return self.get(dup["id"])
        cur = db.execute(
            "INSERT INTO memories(kind, content, tags, importance, source, created, updated) VALUES (?,?,?,?,?,?,?)",
            (kind, content.strip(), tags, importance, source, now, now),
        )
        return self.get(cur.lastrowid)

    def get(self, mem_id: int) -> dict | None:
        return get_db().one("SELECT * FROM memories WHERE id = ?", (mem_id,))

    def update(self, mem_id: int, **fields: Any) -> dict | None:
        allowed = {k: v for k, v in fields.items() if k in {"content", "kind", "tags", "importance"} and v is not None}
        if not allowed:
            return self.get(mem_id)
        sets = ", ".join(f"{k} = ?" for k in allowed)
        get_db().execute(f"UPDATE memories SET {sets}, updated = ? WHERE id = ?", (*allowed.values(), time.time(), mem_id))
        return self.get(mem_id)

    def delete(self, mem_id: int) -> bool:
        return get_db().execute("DELETE FROM memories WHERE id = ?", (mem_id,)).rowcount > 0

    def list(self, limit: int = 500) -> list[dict]:
        return get_db().query("SELECT * FROM memories ORDER BY importance DESC, updated DESC LIMIT ?", (limit,))

    def search(self, query: str, limit: int = 8) -> list[dict]:
        db = get_db()
        q = _fts_query(query)
        rows: list[dict] = []
        if q:
            try:
                rows = db.query(
                    "SELECT m.*, bm25(memories_fts) AS rank FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid "
                    "WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?",
                    (q, limit * 4),
                )
            except Exception:
                rows = []
        if not rows:
            like = f"%{query.strip()[:60]}%"
            rows = db.query("SELECT *, 0 AS rank FROM memories WHERE content LIKE ? OR tags LIKE ? LIMIT ?",
                            (like, like, limit * 4))
        now = time.time()

        def score(r: dict) -> float:
            relevance = -float(r.get("rank") or 0)  # bm25: lower is better
            age_days = (now - r["updated"]) / 86400
            return relevance + 0.6 * r["importance"] + 0.5 * math.exp(-age_days / 30)

        rows.sort(key=score, reverse=True)
        return rows[:limit]

    def recall(self, query: str, k: int = 6) -> list[dict]:
        """Memories to surface automatically at the start of a turn.

        Always includes the user's high-importance preferences, then the best matches.
        """
        db = get_db()
        core = db.query("SELECT * FROM memories WHERE importance >= 5 ORDER BY updated DESC LIMIT 4")
        hits = self.search(query, k) if query.strip() else []
        seen, out = set(), []
        for r in core + hits:
            if r["id"] not in seen:
                seen.add(r["id"])
                out.append(r)
        if out:
            db.execute(f"UPDATE memories SET uses = uses + 1 WHERE id IN ({','.join('?' * len(out))})",
                       [r["id"] for r in out])
        return out[: k + 4]


memory = MemoryStore()
