"""Tiny SQLite store: alert subscribers and the alert log (for de-duplication)."""
from __future__ import annotations

import sqlite3
import time


class Store:
    def __init__(self, path: str = "solperp.db"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS subscribers (chat_id INTEGER PRIMARY KEY, since REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS alerts (key TEXT NOT NULL, kind TEXT NOT NULL, ts REAL NOT NULL, text TEXT);
            CREATE INDEX IF NOT EXISTS alerts_key_kind_ts ON alerts (key, kind, ts);
            """
        )
        self.db.commit()

    def subscribe(self, chat_id: int) -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO subscribers (chat_id, since) VALUES (?, ?)", (int(chat_id), time.time()))
        self.db.commit()
        return cur.rowcount > 0

    def unsubscribe(self, chat_id: int) -> bool:
        cur = self.db.execute("DELETE FROM subscribers WHERE chat_id = ?", (int(chat_id),))
        self.db.commit()
        return cur.rowcount > 0

    def subscribers(self) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT chat_id FROM subscribers ORDER BY since")]

    def recent_alert(self, key: str, kind: str, hours: float) -> bool:
        row = self.db.execute("SELECT 1 FROM alerts WHERE key = ? AND kind = ? AND ts >= ? LIMIT 1",
                              (key, kind, time.time() - hours * 3600)).fetchone()
        return row is not None

    def log_alert(self, key: str, kind: str, text: str = "") -> None:
        self.db.execute("INSERT INTO alerts (key, kind, ts, text) VALUES (?, ?, ?, ?)", (key, kind, time.time(), text))
        self.db.commit()

    def alerts_since(self, hours: float) -> list[tuple]:
        return list(self.db.execute("SELECT key, kind, ts FROM alerts WHERE ts >= ? ORDER BY ts DESC",
                                    (time.time() - hours * 3600,)))
