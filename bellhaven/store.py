"""Proposal + decision store (SQLite). This is what makes daily re-runs safe:
every proposal gets a stable key, and a key that was ever approved/rejected is never queued again."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    key TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    title TEXT NOT NULL,
    confidence TEXT,
    payload TEXT NOT NULL,          -- full proposal JSON (reasons, evidence, ops, expect)
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected | failed | stale
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    decided_at TEXT,
    decision_comment TEXT,
    result TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT, finished_at TEXT, locations INTEGER, accounts INTEGER,
    new_proposals INTEGER, skipped_decided INTEGER, summary TEXT
);
"""

DECIDED = ("approved", "rejected")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def proposal_key(p: dict) -> str:
    """Identity = what we want to change, not when or why. Notes contain dates, so they are excluded."""
    ops = []
    for op in p["ops"]:
        fields = {k: v for k, v in op.get("fields", {}).items() if k != "note"}
        ops.append({"op": op["op"], "account_id": op.get("account_id"), "fields": fields})
    raw = json.dumps({"action": p["action"], "target": p["target"], "ops": ops}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


class Store:
    def __init__(self, path: Path | str = config.DB_PATH):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def sync(self, proposals: list[dict]) -> dict:
        """Insert new proposals; never re-queue decided ones; mark pending ones that disappeared as stale."""
        ts, new, skipped, seen = now(), 0, 0, set()
        for p in proposals:
            k = proposal_key(p)
            seen.add(k)
            row = self.db.execute("SELECT status FROM proposals WHERE key=?", (k,)).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO proposals(key,action,target,title,confidence,payload,status,created_at,last_seen_at)"
                    " VALUES (?,?,?,?,?,?,'pending',?,?)",
                    (k, p["action"], p["target"], p["title"], p.get("confidence"), json.dumps(p), ts, ts))
                new += 1
            else:
                if row["status"] in DECIDED:
                    skipped += 1
                elif row["status"] in ("pending", "stale"):
                    # refresh evidence with today's data, keep it in the queue
                    self.db.execute("UPDATE proposals SET payload=?, title=?, status='pending', last_seen_at=? WHERE key=?",
                                    (json.dumps(p), p["title"], ts, k))
                else:  # failed -> stays failed until someone retries it
                    self.db.execute("UPDATE proposals SET last_seen_at=? WHERE key=?", (ts, k))
        stale = 0
        for row in self.db.execute("SELECT key FROM proposals WHERE status='pending'").fetchall():
            if row["key"] not in seen:
                self.db.execute("UPDATE proposals SET status='stale' WHERE key=?", (row["key"],))
                stale += 1
        self.db.commit()
        return {"new": new, "skipped_decided": skipped, "stale": stale}

    def list(self, statuses: tuple[str, ...]) -> list[dict]:
        q = f"SELECT * FROM proposals WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY action, title"
        out = []
        for r in self.db.execute(q, statuses).fetchall():
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            d["result"] = json.loads(d["result"]) if d["result"] else None
            out.append(d)
        return out

    def get(self, key: str) -> dict | None:
        r = self.db.execute("SELECT * FROM proposals WHERE key=?", (key,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        return d

    def decide(self, key: str, status: str, comment: str = "", result: dict | None = None) -> None:
        self.db.execute("UPDATE proposals SET status=?, decided_at=?, decision_comment=?, result=? WHERE key=?",
                        (status, now(), comment, json.dumps(result) if result else None, key))
        self.db.commit()

    def reopen(self, key: str, note: dict | None = None) -> None:
        """Put a decided proposal back in the review queue. `note` (e.g. what an undo reverted) is kept
        in `result` so the reviewer can still see it while the item is pending."""
        self.db.execute("UPDATE proposals SET status='pending', decided_at=NULL, decision_comment=NULL, result=? WHERE key=?",
                        (json.dumps(note) if note else None, key))
        self.db.commit()

    def log_run(self, **kw) -> None:
        self.db.execute("INSERT INTO runs(started_at,finished_at,locations,accounts,new_proposals,skipped_decided,summary)"
                        " VALUES (:started_at,:finished_at,:locations,:accounts,:new_proposals,:skipped_decided,:summary)", kw)
        self.db.commit()

    def last_run(self) -> dict | None:
        r = self.db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return dict(r) if r else None
