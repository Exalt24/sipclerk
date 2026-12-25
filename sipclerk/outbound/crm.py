"""The CRM table: leads, calls, follow-ups and the do-not-call list, in one SQLite file."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sipclerk.outbound.leads import Upload
from sipclerk.outbound.policy import Decision, Lead

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, company TEXT NOT NULL, phone TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT, last_outcome TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '', sheet_row INTEGER, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calls (
  id TEXT PRIMARY KEY, lead_id INTEGER NOT NULL, attempt INTEGER NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
  disposition TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', duration_s REAL, ringout_id TEXT NOT NULL DEFAULT '',
  transcript TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS dnc (phone TEXT PRIMARY KEY, reason TEXT NOT NULL, added_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS followups (
  id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, lead_id INTEGER NOT NULL, kind TEXT NOT NULL, due_at TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '', draft TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, UNIQUE (call_id, kind));
"""


def _iso(at: datetime | None) -> str | None:
    return at.astimezone(timezone.utc).isoformat() if at else None


def _lead(row: sqlite3.Row) -> Lead:
    due = datetime.fromisoformat(row["next_attempt_at"]) if row["next_attempt_at"] else None
    return Lead(row["id"], row["name"], row["company"], row["phone"], row["status"], row["attempts"], due, row["last_outcome"], row["note"])


class Crm:
    def __init__(self, path: Path | str = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.execute("UPDATE leads SET status='retry' WHERE status='calling'")  # a run that died mid call: the attempt stays counted
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # ---- leads

    def add_upload(self, upload: Upload, now: datetime) -> list[int]:
        ids = []
        with self.db:
            for x in upload.accepted:
                status, note = ("do_not_call", "on the do-not-call list at upload") if x.suppressed else ("new", "")
                cur = self.db.execute("INSERT INTO leads (name, company, phone, status, note, updated_at) VALUES (?,?,?,?,?,?)",
                                      (x.name, x.company, x.phone, status, note, _iso(now)))
                ids.append(cur.lastrowid)
        return ids

    def leads(self) -> list[Lead]:
        return [_lead(r) for r in self.db.execute("SELECT * FROM leads ORDER BY id")]

    def lead(self, lead_id: int) -> Lead:
        return _lead(self.db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone())

    def phones(self) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT phone FROM leads")}

    def save_started(self, lead: Lead, now: datetime) -> None:
        with self.db:
            self.db.execute("UPDATE leads SET status=?, attempts=?, next_attempt_at=NULL, updated_at=? WHERE id=?",
                            (lead.status, lead.attempts, _iso(now), lead.id))

    def apply(self, lead_id: int, decision: Decision, disposition: str, now: datetime) -> None:
        with self.db:
            self.db.execute("UPDATE leads SET status=?, attempts=?, next_attempt_at=?, last_outcome=?, note=?, updated_at=? WHERE id=?",
                            (decision.status, decision.attempts, _iso(decision.next_attempt_at), disposition, decision.why, _iso(now), lead_id))

    def sheet_row(self, lead_id: int) -> int | None:
        return self.db.execute("SELECT sheet_row FROM leads WHERE id=?", (lead_id,)).fetchone()[0]

    def set_sheet_row(self, lead_id: int, row: int) -> None:
        with self.db:
            self.db.execute("UPDATE leads SET sheet_row=? WHERE id=?", (row, lead_id))

    # ---- do not call

    def dnc(self) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT phone FROM dnc")}

    def dnc_entries(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM dnc ORDER BY added_at")]

    def add_dnc(self, phone: str, reason: str, now: datetime) -> None:
        """Suppress a number and every open lead that carries it."""
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO dnc (phone, reason, added_at) VALUES (?,?,?)", (phone, reason, _iso(now)))
            self.db.execute("UPDATE leads SET status='do_not_call', next_attempt_at=NULL, note=? WHERE phone=? AND status!='calling'",
                            (reason, phone))

    # ---- calls

    def start_call(self, call_id: str, lead: Lead, now: datetime) -> None:
        with self.db:
            self.db.execute("INSERT INTO calls (id, lead_id, attempt, started_at) VALUES (?,?,?,?)", (call_id, lead.id, lead.attempts, _iso(now)))

    def finish_call(self, call_id: str, *, now: datetime, disposition: str, summary: str, duration_s: float, ringout_id: str,
                    transcript: list[dict]) -> None:
        with self.db:
            self.db.execute("UPDATE calls SET ended_at=?, disposition=?, summary=?, duration_s=?, ringout_id=?, transcript=? WHERE id=?",
                            (_iso(now), disposition, summary, duration_s, ringout_id, json.dumps(transcript), call_id))

    def calls(self) -> list[dict]:
        rows = self.db.execute("SELECT calls.*, leads.name, leads.company, leads.phone FROM calls JOIN leads ON leads.id=calls.lead_id "
                               "ORDER BY calls.rowid")
        return [{**dict(r), "transcript": json.loads(r["transcript"])} for r in rows]

    # ---- follow-ups

    def add_followup(self, *, call_id: str, lead_id: int, kind: str, due_at: str, detail: str, draft: str, now: datetime) -> bool:
        """False when this call already has a follow-up of this kind, so a redelivered webhook makes no second task."""
        with self.db:
            cur = self.db.execute("INSERT OR IGNORE INTO followups (call_id, lead_id, kind, due_at, detail, draft, created_at) VALUES (?,?,?,?,?,?,?)",
                                  (call_id, lead_id, kind, due_at, detail, draft, _iso(now)))
        return cur.rowcount == 1

    def followups(self) -> list[dict]:
        rows = self.db.execute("SELECT followups.*, leads.name, leads.company, leads.phone FROM followups JOIN leads ON leads.id=followups.lead_id "
                               "ORDER BY followups.id")
        return [dict(r) for r in rows]
