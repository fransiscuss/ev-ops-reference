"""SQLite ledger for write intents.

Design point the article leans on: the idempotency key is a UNIQUE column on the
record itself, not a row in a separate short-TTL cache. A dedupe record that can
expire independently of the data it protects is how you get a second create-order
24 hours later. Here the write and the key live in the same row, in the same
transaction, so neither can outlive the other.
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_writes (
    ticket_id       TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    fingerprint     TEXT NOT NULL,
    intent          TEXT NOT NULL,
    site_id         TEXT NOT NULL,
    charger_id      TEXT NOT NULL,
    connector_id    INTEGER NOT NULL,
    priority        TEXT NOT NULL,
    summary         TEXT NOT NULL,
    requested_by    TEXT NOT NULL,
    evidence_refs   TEXT NOT NULL,
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
    transaction_id INT PRIMARY KEY,
    ticket_id      TEXT UNIQUE NOT NULL,
    outbox_id      TEXT NOT NULL UNIQUE,
    status         TEXT NOT NULL,
    attempts       INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    subject TEXT NOT NULL,
    detail  TEXT
);
"""

WRITE_COLUMNS = (
    "ticket_id", "idempotency_key", "fingerprint", "intent", "site_id", "charger_id",
    "connector_id", "priority", "summary", "requested_by", "evidence_refs", "status",
    "attempts", "last_error", "created_at", "updated_at",
)


def utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def ticket_id_for(idempotency_key: str) -> str:
    """Deterministic id so the evidence is reproducible across runs."""
    return "WO-" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:8].upper()


class Store:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self._conn = sqlite3.connect(self.path, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    # --- reads -------------------------------------------------------------
    def find_by_key(self, key: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM agent_writes WHERE idempotency_key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def get(self, ticket_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM agent_writes WHERE ticket_id = ?", (ticket_id,)).fetchone()
        return dict(row) if row else None

    def outbox_for(self, ticket_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM outbox WHERE ticket_id = ?", (ticket_id,)).fetchone()
        return dict(row) if row else None

    def count_by_key(self, key: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM agent_writes WHERE idempotency_key = ?", (key,)
        ).fetchone()
        return int(row[0])

    def all_rows(self) -> list[dict]:
        return [dict(r) for r in self._conn.execute("SELECT * FROM agent_writes ORDER BY created_at, ticket_id")]

    def total_writes(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM agent_writes").fetchone()[0]

    def total_outbox(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    def writes_in_status(self, *statuses: str) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        rows = self._conn.execute(
            f"SELECT * FROM agent_writes WHERE status IN ({marks}) ORDER BY created_at, ticket_id", statuses
        ).fetchall()
        return [dict(r) for r in rows]

    def audit_for(self, subject: str) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM audit WHERE subject = ? ORDER BY seq", (subject,)).fetchall()
        return [dict(r) for r in rows]

    # --- writes ------------------------------------------------------------
    def insert_write(self, conn: sqlite3.Connection, row: dict) -> None:
        placeholders = ", ".join(f":{c}" for c in WRITE_COLUMNS)
        columns = ", ".join(WRITE_COLUMNS)
        conn.execute(f"INSERT INTO agent_writes ({columns}) VALUES ({placeholders})", row)
        conn.execute(
            "INSERT INTO outbox (ticket_id, outbox_id, status, attempts, next_attempt_at, created_at, updated_at)"
            " VALUES (:ticket_id, :outbox_id, 'pending', 0, NULL, :created_at, :created_at)",
            row,
        )
        conn.execute(
            "INSERT INTO audit (at, actor, action, subject, detail) VALUES (?, 'facade', 'committed', ?, ?)",
            (row["created_at"], row["ticket_id"], f"key={row['idempotency_key']} fp={row['fingerprint']}"),
        )

    def set_status(self, conn: sqlite3.Connection, ticket_id: str, status: str, at_s: float,
                   *, error: str | None = None) -> None:
        conn.execute(
            "UPDATE agent_writes SET status = ?, last_error = ?, updated_at = ? WHERE ticket_id = ?",
            (status, error, utc(at_s), ticket_id),
        )

    def set_outbox(self, conn: sqlite3.Connection, ticket_id: str, *, attempts: int,
                   next_attempt_at: str | None, status: str, at_s: float) -> None:
        conn.execute(
            "UPDATE outbox SET attempts = ?, next_attempt_at = ?, status = ?, updated_at = ? WHERE ticket_id = ?",
            (attempts, next_attempt_at, status, utc(at_s), ticket_id),
        )

    def bump_attempts(self, conn: sqlite3.Connection, ticket_id: str, attempts: int, at_s: float) -> None:
        conn.execute(
            "UPDATE agent_writes SET attempts = ?, updated_at = ? WHERE ticket_id = ?",
            (attempts, utc(at_s), ticket_id),
        )

    def audit(self, conn: sqlite3.Connection, at_s: float, actor: str, action: str,
              subject: str, detail: str = "") -> None:
        conn.execute(
            "INSERT INTO audit (at, actor, action, subject, detail) VALUES (?,?,?,?,?)",
            (utc(at_s), actor, action, subject, detail),
        )
