"""SQLite store for invoices, their review status and an append-only audit log."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL,
    vendor_key TEXT NOT NULL,
    invoice_number TEXT NOT NULL,
    vendor_id TEXT,
    status TEXT NOT NULL,
    data TEXT NOT NULL,
    issues TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    status_before TEXT,
    status_after TEXT NOT NULL,
    note TEXT,
    at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ConflictError(Exception):
    pass


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def existing_keys(self) -> list[tuple[str, str]]:
        return [(r["vendor_key"], r["invoice_number"]) for r in
                self.db.execute("SELECT vendor_key, invoice_number FROM invoices WHERE status != 'rejected'")]

    def add(self, document_id: str, vendor_key: str, invoice_number: str, vendor_id: Optional[str],
            status: str, data: dict, issues: list[dict], actor: str) -> int:
        with self.db:
            cur = self.db.execute(
                "INSERT INTO invoices (document_id, vendor_key, invoice_number, vendor_id, status, data, issues,"
                " created_at) VALUES (?,?,?,?,?,?,?,?)",
                (document_id, vendor_key, invoice_number.upper(), vendor_id, status,
                 json.dumps(data, default=str), json.dumps(issues), now()))
            self._audit(cur.lastrowid, actor, "ingested", None, status, f"{len(issues)} issue(s)")
            return cur.lastrowid

    def get(self, invoice_id: int) -> Optional[dict]:
        r = self.db.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        return self._row(r) if r else None

    def list_invoices(self, status: Optional[str] = None) -> list[dict]:
        if status:
            rows = self.db.execute("SELECT * FROM invoices WHERE status = ? ORDER BY id", (status,))
        else:
            rows = self.db.execute("SELECT * FROM invoices ORDER BY id")
        return [self._row(r) for r in rows]

    def decide(self, invoice_id: int, expected_version: int, actor: str, new_status: str, note: str) -> dict:
        """Optimistic locking: the update only lands if nobody changed the invoice since it was read."""
        with self.db:
            current = self.get(invoice_id)
            cur = self.db.execute(
                "UPDATE invoices SET status = ?, version = version + 1 WHERE id = ? AND version = ?",
                (new_status, invoice_id, expected_version))
            if cur.rowcount != 1:
                raise ConflictError("invoice changed since it was read; reload and try again")
            self._audit(invoice_id, actor, new_status, current["status"], new_status, note)
        return self.get(invoice_id)

    def audit(self, invoice_id: int) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT actor, action, status_before, status_after, note, at FROM audit_log"
            " WHERE invoice_id = ? ORDER BY id", (invoice_id,))]

    def _audit(self, invoice_id, actor, action, before, after, note):
        self.db.execute(
            "INSERT INTO audit_log (invoice_id, actor, action, status_before, status_after, note, at)"
            " VALUES (?,?,?,?,?,?,?)", (invoice_id, actor, action, before, after, note, now()))

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["data"] = json.loads(d["data"])
        d["issues"] = json.loads(d["issues"])
        return d
