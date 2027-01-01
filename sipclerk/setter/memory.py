"""What the setter remembers, in the same SQLite file as the dialer's CRM: each caller by phone number (their answers, email and booking), each call,
and the agency's answers to questions in a full text index.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS callers (phone TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS setter_calls (
  call_id TEXT PRIMARY KEY, phone TEXT NOT NULL, direction TEXT NOT NULL, at TEXT NOT NULL, record TEXT NOT NULL,
  crm_synced INTEGER NOT NULL DEFAULT 0, crm TEXT NOT NULL DEFAULT '{}');
"""
# words that say nothing about which answer is wanted
STOP = set("a about am an and any are at be been but by can could did do does else for from get had has have how i if in is it its me much my of on "
           "or our really so some than that the their them then there these they thing things this to us very was we what when where which who why "
           "will with would work you your".split())


class Memory:
    def __init__(self, db: sqlite3.Connection, knowledge: list[dict] | None = None):
        self.db = db
        self.db.executescript(SCHEMA)
        self.db.execute("DROP TABLE IF EXISTS knowledge")  # rebuilt from the campaign file at every start
        self.db.execute("CREATE VIRTUAL TABLE knowledge USING fts5(ask, answer UNINDEXED, tokenize='porter unicode61')")
        self.db.executemany("INSERT INTO knowledge (ask, answer) VALUES (?, ?)", [(k["ask"], k["answer"]) for k in knowledge or []])
        self.db.commit()

    def lookup(self, question: str) -> str | None:
        """The answer whose wording shares the most telling words with the question, or None when it shares none."""
        words = [w for w in re.findall(r"[a-z0-9]+", question.lower()) if w not in STOP and len(w) > 2]
        if not words:
            return None
        query = " OR ".join(f'"{w}"' for w in dict.fromkeys(words))
        row = self.db.execute("SELECT answer FROM knowledge WHERE knowledge MATCH ? ORDER BY bm25(knowledge) LIMIT 1", (query,)).fetchone()
        return row[0] if row else None

    def answers(self) -> list[tuple[str, str]]:
        """Every (question as people word it, answer) the agency has."""
        return [(r[0], r[1]) for r in self.db.execute("SELECT ask, answer FROM knowledge ORDER BY rowid")]

    def recall(self, phone: str) -> dict:
        row = self.db.execute("SELECT data FROM callers WHERE phone=?", (phone,)).fetchone()
        return json.loads(row[0]) if row else {}

    def remember(self, phone: str, **changes) -> dict:
        """Merge what this call learned into what was known. `booking=None` forgets a cancelled one; an empty value never overwrites a known one."""
        data = self.recall(phone)
        for key, value in changes.items():
            if key == "booking":
                data["booking"] = value
            elif key == "fields":
                data["fields"] = {**data.get("fields", {}), **value}
            elif value:
                data[key] = value
        with self.db:
            self.db.execute("INSERT INTO callers (phone, data) VALUES (?, ?) ON CONFLICT(phone) DO UPDATE SET data=excluded.data",
                            (phone, json.dumps(data)))
        return data

    def save_call(self, call_id: str, phone: str, direction: str, at: datetime, record: dict) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO setter_calls (call_id, phone, direction, at, record) VALUES (?, ?, ?, ?, ?)",
                            (call_id, phone, direction, at.isoformat(), json.dumps(record)))

    def synced(self, call_id: str, refs: dict) -> None:
        with self.db:
            self.db.execute("UPDATE setter_calls SET crm_synced=1, crm=? WHERE call_id=?", (json.dumps(refs), call_id))

    def unsynced(self) -> list[tuple[str, dict]]:
        """Calls the CRM has not taken yet (it was down or refused), oldest first."""
        rows = self.db.execute("SELECT call_id, record FROM setter_calls WHERE crm_synced=0 ORDER BY at")
        return [(r[0], json.loads(r[1])) for r in rows]
