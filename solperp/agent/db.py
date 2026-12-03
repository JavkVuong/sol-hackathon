"""SQLite persistence for the agent: recorded observations (for replays), paper trades, policy versions, lessons.
Uses the same database file as the bot's `Store`, in tables of its own."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager

from .obs import Obs
from .paper import Trade
from .policy import Policy

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_obs (ts REAL NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS agent_obs_ts ON agent_obs (ts);
CREATE TABLE IF NOT EXISTS paper_trades (id INTEGER PRIMARY KEY, key TEXT NOT NULL, opened_ts REAL NOT NULL,
                                         closed_ts REAL, net REAL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS paper_trades_closed ON paper_trades (closed_ts);
CREATE TABLE IF NOT EXISTS agent_policy (version INTEGER PRIMARY KEY, ts REAL NOT NULL, note TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agent_lessons (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agent_meta (k TEXT PRIMARY KEY, v TEXT);
"""


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path, check_same_thread=False, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")          # readers (review thread) never block the writer
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript(SCHEMA)
    db.commit()
    return db


def load_samples(path: str, since: float = 0.0, until: float | None = None) -> list[tuple[float, list[Obs]]]:
    """Recorded observations grouped by check time. Opens its own connection so it can run in a worker thread."""
    db = sqlite3.connect(path, timeout=30)
    out: list[tuple[float, list[Obs]]] = []
    try:
        rows = db.execute("SELECT ts, key, data FROM agent_obs WHERE ts >= ? AND ts <= ? ORDER BY ts, key",
                          (since, until if until is not None else 9e18))
        for ts, key, data in rows:                   # row by row: the JSON text is never all in memory at once
            if not out or out[-1][0] != ts:
                out.append((ts, []))
            out[-1][1].append(Obs.from_json(key, data))
    finally:
        db.close()
    return out


class AgentDB:
    def __init__(self, path: str):
        self.path = path
        self.db = connect(path)
        self._batch = False

    @contextmanager
    def batch(self):
        """Group the writes of one check into one transaction."""
        self._batch = True
        try:
            yield self
        finally:
            self._batch = False
            self.db.commit()

    def _commit(self) -> None:
        if not self._batch:
            self.db.commit()

    # ---------------------------------------------------------------- observations
    def record(self, ts: float, obs: list[Obs]) -> None:
        self.db.executemany("INSERT INTO agent_obs (ts, key, data) VALUES (?, ?, ?)",
                            [(ts, o.key, o.to_json()) for o in obs])
        self._commit()

    def samples(self, since: float = 0.0, until: float | None = None):
        return load_samples(self.path, since, until)

    def history_span(self) -> tuple[float | None, float | None, int]:
        lo, hi, n = self.db.execute("SELECT MIN(ts), MAX(ts), COUNT(DISTINCT ts) FROM agent_obs").fetchone()
        return lo, hi, n or 0

    def prune(self, keep_days: float, now: float | None = None) -> int:
        cur = self.db.execute("DELETE FROM agent_obs WHERE ts < ?", ((now or time.time()) - keep_days * 86400,))
        self._commit()
        return cur.rowcount

    # ---------------------------------------------------------------- trades
    def save_trade(self, t: Trade) -> None:
        self.db.execute("INSERT OR REPLACE INTO paper_trades (id, key, opened_ts, closed_ts, net, data) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (t.id, t.key, t.opened_ts, t.closed_ts, t.net, json.dumps(t.to_dict())))
        self._commit()

    def open_trades(self) -> list[Trade]:
        rows = self.db.execute("SELECT data FROM paper_trades WHERE closed_ts IS NULL ORDER BY id")
        return [Trade.from_dict(json.loads(r[0])) for r in rows]

    def closed_trades(self, limit: int | None = None, since: float = 0.0) -> list[Trade]:
        """Most recently closed first."""
        q = "SELECT data FROM paper_trades WHERE closed_ts IS NOT NULL AND closed_ts >= ? ORDER BY closed_ts DESC, id DESC"
        rows = self.db.execute(q + (" LIMIT ?" if limit else ""), (since, limit) if limit else (since,))
        return [Trade.from_dict(json.loads(r[0])) for r in rows]

    def max_trade_id(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(id), 0) FROM paper_trades").fetchone()[0]

    # ---------------------------------------------------------------- policy and lessons
    def save_policy(self, version: int, ts: float, policy: Policy, note: str = "") -> None:
        self.db.execute("INSERT OR REPLACE INTO agent_policy (version, ts, note, data) VALUES (?, ?, ?, ?)",
                        (version, ts, note, json.dumps(policy.to_dict())))
        self._commit()

    def latest_policy(self) -> tuple[int, float, dict] | None:
        r = self.db.execute("SELECT version, ts, data FROM agent_policy ORDER BY version DESC LIMIT 1").fetchone()
        return (r[0], r[1], json.loads(r[2])) if r else None

    def first_policy(self) -> dict | None:
        r = self.db.execute("SELECT data FROM agent_policy ORDER BY version LIMIT 1").fetchone()
        return json.loads(r[0]) if r else None

    def add_lesson(self, ts: float, entry: dict) -> int:
        cur = self.db.execute("INSERT INTO agent_lessons (ts, data) VALUES (?, ?)", (ts, json.dumps(entry)))
        self._commit()
        return cur.lastrowid

    def lessons(self, actions: tuple = ("applied", "reverted", "rejected")) -> list[dict]:
        out = []
        for i, ts, data in self.db.execute("SELECT id, ts, data FROM agent_lessons ORDER BY id"):
            e = json.loads(data)
            if e.get("action") in actions:
                out.append({**e, "id": i, "ts": ts})
        return out

    # ---------------------------------------------------------------- small key/value state
    def meta(self, k: str, default=None):
        r = self.db.execute("SELECT v FROM agent_meta WHERE k = ?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def set_meta(self, k: str, v) -> None:
        self.db.execute("INSERT OR REPLACE INTO agent_meta (k, v) VALUES (?, ?)", (k, json.dumps(v)))
        self._commit()
