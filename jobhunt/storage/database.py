"""SQLite connection handling and schema migrations.

SQLite is deliberate: the whole point is a durable, queryable dedupe index
that survives restarts, and it ships with Python. No server, no extra
dependency, one file under data/.
"""

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA = """
-- One row per distinct posting, keyed by its content fingerprint.
-- The primary key IS the deduplication mechanism: a posting already in this
-- table is never re-reported, no matter which board it turns up on again.
CREATE TABLE IF NOT EXISTS jobs (
    fingerprint   TEXT PRIMARY KEY,
    source        TEXT NOT NULL,
    title         TEXT NOT NULL,
    company       TEXT NOT NULL DEFAULT '',
    url           TEXT NOT NULL DEFAULT '',
    location      TEXT NOT NULL DEFAULT '',
    description   TEXT NOT NULL DEFAULT '',
    tags          TEXT NOT NULL DEFAULT '',
    track         TEXT,
    score         INTEGER NOT NULL DEFAULT 0,
    hits          TEXT NOT NULL DEFAULT '',
    posted_at     TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    times_seen    INTEGER NOT NULL DEFAULT 1,
    notified_at   TEXT,
    first_run_id  INTEGER
);

CREATE INDEX IF NOT EXISTS idx_jobs_track      ON jobs(track);
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at);
CREATE INDEX IF NOT EXISTS idx_jobs_notified   ON jobs(notified_at);
CREATE INDEX IF NOT EXISTS idx_jobs_url        ON jobs(url);

-- One row per crawl, so a failing cron run leaves a trace.
CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL DEFAULT 'running',
    raw_count     INTEGER NOT NULL DEFAULT 0,
    matched_count INTEGER NOT NULL DEFAULT 0,
    new_count     INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    notified      INTEGER NOT NULL DEFAULT 0,
    error         TEXT
);

-- Per-source outcome for each run: which board died, and when it started dying.
CREATE TABLE IF NOT EXISTS source_stats (
    run_id      INTEGER NOT NULL,
    source      TEXT NOT NULL,
    ok          INTEGER NOT NULL,
    job_count   INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    PRIMARY KEY (run_id, source),
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the database, creating and migrating it if needed."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # WAL keeps a long crawl from blocking a concurrent read (e.g. `stats`
    # while the cron run is mid-fetch).
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _set_meta(conn, "schema_version", str(SCHEMA_VERSION))
    conn.commit()
    return conn


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default
