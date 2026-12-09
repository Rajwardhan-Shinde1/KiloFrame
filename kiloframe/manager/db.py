"""SQLite storage for the Manager's queue (WAL, one lock, like Kilowatcher's db.py)."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT, renderer TEXT, scene TEXT, output TEXT, device TEXT,
  frame_start INTEGER, frame_end INTEGER, chunk INTEGER,
  priority INTEGER, options_json TEXT,
  paused INTEGER DEFAULT 0, cancelled INTEGER DEFAULT 0,
  created_at REAL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER REFERENCES jobs(id),
  frame_start INTEGER, frame_end INTEGER,
  needs_json TEXT DEFAULT '{}',
  state TEXT DEFAULT 'queued',          -- queued | running | done | failed | cancelled
  attempts INTEGER DEFAULT 0,
  worker TEXT, last_failed_worker TEXT, failed_at REAL, last_error TEXT, last_oom INTEGER DEFAULT 0,
  started_at REAL, heartbeat_at REAL, finished_at REAL,
  progress_json TEXT DEFAULT '{}', energy_json TEXT, frames_done TEXT DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS tasks_state ON tasks(state);
CREATE TABLE IF NOT EXISTS workers (
  id TEXT PRIMARY KEY, name TEXT, caps_json TEXT, last_seen REAL,
  secret_hash TEXT, paired_at REAL, update_requested INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS thumbs (
  task_id INTEGER, frame INTEGER, file TEXT, PRIMARY KEY (task_id, frame)
);
"""


class DB:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.c = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA synchronous=NORMAL")
        self.c.executescript(SCHEMA)

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.c.execute(sql, args).fetchall()

    def one(self, sql: str, args=()) -> sqlite3.Row | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args=()) -> int:
        """Execute and commit; returns lastrowid."""
        with self.lock:
            cur = self.c.execute(sql, args)
            self.c.commit()
            return cur.lastrowid
