"""SQLite storage layer for the translation handoff service.

SQLite is used in WAL mode with a single connection per request and a
process-wide write lock, which is sufficient for this small handoff tool
and keeps behavior deterministic under concurrent FastAPI requests.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = os.environ.get("HANDOFF_DB_PATH", str(Path(__file__).resolve().parent.parent / "data" / "handoff.db"))

_write_lock = threading.RLock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_db_path() -> str:
    return os.environ.get("HANDOFF_DB_PATH", DEFAULT_DB_PATH)


def _connect(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = _connect(get_db_path())
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_tx() -> Iterator[sqlite3.Connection]:
    """Serialise all writes so SQLite never sees a write-starvation deadlock."""
    with _write_lock:
        conn = _connect(get_db_path())
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_no      TEXT NOT NULL UNIQUE,
    manual_no     TEXT NOT NULL,
    chapter       TEXT NOT NULL,
    source_text   TEXT NOT NULL,
    translation   TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS manuscripts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    manuscript_no TEXT NOT NULL UNIQUE,
    received_at  TEXT NOT NULL,
    withdrawn    INTEGER NOT NULL DEFAULT 0,
    withdrawn_at TEXT,
    note         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS review_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    manuscript_id INTEGER NOT NULL REFERENCES manuscripts(id) ON DELETE CASCADE,
    manual_no     TEXT NOT NULL,
    chapter       TEXT NOT NULL,
    source_text   TEXT NOT NULL,
    translation   TEXT NOT NULL,
    UNIQUE(manuscript_id, manual_no, chapter, source_text)
);

CREATE INDEX IF NOT EXISTS idx_review_lookup
    ON review_items(manual_no, chapter, source_text);

CREATE TABLE IF NOT EXISTS packages (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    package_no     TEXT NOT NULL UNIQUE,
    created_at     TEXT NOT NULL,
    entry_count    INTEGER NOT NULL,
    prefilled_count INTEGER NOT NULL,
    missing_count  INTEGER NOT NULL,
    conflict_count INTEGER NOT NULL,
    retained_count INTEGER NOT NULL,
    snapshot_json  TEXT NOT NULL
);
"""


def init_db() -> None:
    with write_tx() as conn:
        conn.executescript(SCHEMA)
