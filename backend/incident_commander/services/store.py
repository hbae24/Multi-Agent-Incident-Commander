"""SQLite persistence for investigations, the live event log and evaluation runs.

LangGraph's own checkpointer (a separate SQLite file) stores graph state; this store holds the
application-level index plus an append-only event log that the SSE endpoint replays.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS investigations (
  id TEXT PRIMARY KEY, scenario_id TEXT NOT NULL, architecture TEXT NOT NULL, reasoner TEXT NOT NULL,
  title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  root_cause TEXT, confidence REAL, error TEXT
);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, investigation_id TEXT NOT NULL, ts TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_inv ON events(investigation_id, seq);
CREATE TABLE IF NOT EXISTS eval_runs (
  id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL, config TEXT NOT NULL,
  progress REAL NOT NULL DEFAULT 0, results TEXT, error TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---------------------------------------------------------------- investigations
    def create_investigation(self, **row: Any) -> None:
        row = {**row, "created_at": now(), "updated_at": now()}
        with self._lock, self._conn() as c:
            c.execute(f"INSERT INTO investigations ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))

    def update_investigation(self, inv_id: str, **fields: Any) -> None:
        fields["updated_at"] = now()
        with self._lock, self._conn() as c:
            c.execute(f"UPDATE investigations SET {','.join(f'{k}=?' for k in fields)} WHERE id=?", [*fields.values(), inv_id])

    def get_investigation(self, inv_id: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM investigations WHERE id=?", (inv_id,)).fetchone()
        return dict(r) if r else None

    def list_investigations(self, limit: int = 100) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM investigations ORDER BY created_at DESC LIMIT ?", (limit,))]

    def delete_investigation(self, inv_id: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM events WHERE investigation_id=?", (inv_id,))
            c.execute("DELETE FROM investigations WHERE id=?", (inv_id,))

    # ---------------------------------------------------------------- events
    def add_event(self, inv_id: str, kind: str, payload: dict) -> int:
        with self._lock, self._conn() as c:
            cur = c.execute("INSERT INTO events (investigation_id, ts, kind, payload) VALUES (?,?,?,?)",
                            (inv_id, now(), kind, json.dumps(payload, default=str)))
            return int(cur.lastrowid)

    def events_after(self, inv_id: str, after_seq: int = 0, limit: int = 500) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM events WHERE investigation_id=? AND seq>? ORDER BY seq LIMIT ?", (inv_id, after_seq, limit)).fetchall()
        return [{"seq": r["seq"], "ts": r["ts"], "kind": r["kind"], "payload": json.loads(r["payload"])} for r in rows]

    # ---------------------------------------------------------------- evals
    def create_eval(self, run_id: str, config: dict) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO eval_runs (id, created_at, status, config) VALUES (?,?,?,?)", (run_id, now(), "running", json.dumps(config)))

    def update_eval(self, run_id: str, **fields: Any) -> None:
        if "results" in fields and not isinstance(fields["results"], str):
            fields["results"] = json.dumps(fields["results"], default=str)
        with self._lock, self._conn() as c:
            c.execute(f"UPDATE eval_runs SET {','.join(f'{k}=?' for k in fields)} WHERE id=?", [*fields.values(), run_id])

    def get_eval(self, run_id: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM eval_runs WHERE id=?", (run_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["config"] = json.loads(d["config"])
        d["results"] = json.loads(d["results"]) if d["results"] else None
        return d

    def list_evals(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id, created_at, status, config, progress, error FROM eval_runs ORDER BY created_at DESC").fetchall()
        return [{**dict(r), "config": json.loads(r["config"])} for r in rows]
