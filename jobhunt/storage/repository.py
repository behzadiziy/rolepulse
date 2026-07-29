"""All database access lives here — the rest of the app never writes SQL.

The repository is what makes duplicate suppression durable: `partition`
splits a freshly-scraped batch into jobs never seen before and jobs already
on record, and only the former ever reach the exporters or Telegram.
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from ..common.dates import now_utc, parse_date
from ..models import Job
from .database import connect

# Rows imported from the old seen_jobs.json carry a fingerprint but no content.
# They exist purely to suppress duplicates, and get backfilled with real data
# the first time the posting is scraped again.
LEGACY_SOURCE = "legacy"


class JobRepository:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.conn: sqlite3.Connection = connect(db_path)

    # ── lifecycle ────────────────────────────────────────────────────────────

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "JobRepository":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ── deduplication ────────────────────────────────────────────────────────

    def known_fingerprints(self) -> set[str]:
        rows = self.conn.execute("SELECT fingerprint FROM jobs")
        return {row["fingerprint"] for row in rows}

    def partition(self, jobs: list[Job]) -> tuple[list[Job], list[Job]]:
        """Split a scraped batch into (new, already-known).

        This is the duplicate gate. Anything whose fingerprint is already in
        the database is returned as known and is never re-exported or re-sent.
        """
        known = self.known_fingerprints()
        fresh, seen = [], []
        for job in jobs:
            (seen if job.fingerprint in known else fresh).append(job)
        return fresh, seen

    # ── writes ───────────────────────────────────────────────────────────────

    def record(self, jobs: list[Job], run_id: int | None = None) -> tuple[int, int]:
        """Persist a batch. Returns (inserted, updated).

        New jobs are inserted; jobs already on record just get their
        last_seen_at and times_seen bumped, which is how we can tell a
        long-running posting from a fresh one.
        """
        now = now_utc().isoformat()
        inserted = updated = 0

        # Which fingerprints already exist, read once up front.
        #
        # The obvious way to tell an insert from an upsert is a RETURNING
        # clause, but that needs SQLite >= 3.35 and enterprise distros lag
        # badly: RHEL/Rocky 9 ships 3.34.1, RHEL 8 ships 3.26. One SELECT
        # here keeps this working everywhere ON CONFLICT does (3.24+).
        existing = self.known_fingerprints()

        for job in jobs:
            row = {
                "fingerprint": job.fingerprint,
                "source": job.source,
                "title": job.title,
                "company": job.company,
                "url": job.url,
                "location": job.location,
                "description": job.description,
                "tags": job.tags,
                "track": job.track,
                "score": job.score,
                "hits": json.dumps(job.hits),
                "posted_at": job.posted_at.isoformat() if job.posted_at else None,
                "first_seen_at": now,
                "last_seen_at": now,
                "first_run_id": run_id,
                "legacy": LEGACY_SOURCE,
            }
            is_new = job.fingerprint not in existing
            self.conn.execute(
                """
                INSERT INTO jobs (
                    fingerprint, source, title, company, url, location,
                    description, tags, track, score, hits, posted_at,
                    first_seen_at, last_seen_at, first_run_id
                ) VALUES (
                    :fingerprint, :source, :title, :company, :url, :location,
                    :description, :tags, :track, :score, :hits, :posted_at,
                    :first_seen_at, :last_seen_at, :first_run_id
                )
                ON CONFLICT(fingerprint) DO UPDATE SET
                    last_seen_at = excluded.last_seen_at,
                    times_seen   = jobs.times_seen + 1,
                    score        = excluded.score,
                    track        = excluded.track,
                    -- Content fields are only overwritten for legacy
                    -- placeholders. Otherwise the original attribution wins,
                    -- so `source` stays "where we first found it" rather than
                    -- "whichever board listed it most recently".
                    source      = CASE WHEN jobs.source = :legacy THEN excluded.source      ELSE jobs.source      END,
                    title       = CASE WHEN jobs.source = :legacy THEN excluded.title       ELSE jobs.title       END,
                    company     = CASE WHEN jobs.source = :legacy THEN excluded.company     ELSE jobs.company     END,
                    url         = CASE WHEN jobs.source = :legacy THEN excluded.url         ELSE jobs.url         END,
                    location    = CASE WHEN jobs.source = :legacy THEN excluded.location    ELSE jobs.location    END,
                    description = CASE WHEN jobs.source = :legacy THEN excluded.description ELSE jobs.description END,
                    tags        = CASE WHEN jobs.source = :legacy THEN excluded.tags        ELSE jobs.tags        END,
                    hits        = CASE WHEN jobs.source = :legacy THEN excluded.hits        ELSE jobs.hits        END,
                    posted_at   = CASE WHEN jobs.source = :legacy THEN excluded.posted_at   ELSE jobs.posted_at   END
                """,
                row,
            )

            if is_new:
                inserted += 1
                existing.add(job.fingerprint)  # guard against repeats in one batch
            else:
                updated += 1

        self.conn.commit()
        return inserted, updated

    def mark_notified(self, fingerprints: list[str]) -> None:
        if not fingerprints:
            return
        now = now_utc().isoformat()
        self.conn.executemany(
            "UPDATE jobs SET notified_at = ? WHERE fingerprint = ?",
            [(now, fp) for fp in fingerprints],
        )
        self.conn.commit()

    # ── run bookkeeping ──────────────────────────────────────────────────────

    def start_run(self) -> int:
        cursor = self.conn.execute(
            "INSERT INTO runs (started_at) VALUES (?)", (now_utc().isoformat(),)
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        status: str = "ok",
        raw: int = 0,
        matched: int = 0,
        new: int = 0,
        duplicates: int = 0,
        notified: int = 0,
        error: str | None = None,
    ) -> None:
        self.conn.execute(
            """
            UPDATE runs SET finished_at = ?, status = ?, raw_count = ?,
                matched_count = ?, new_count = ?, duplicate_count = ?,
                notified = ?, error = ?
            WHERE id = ?
            """,
            (now_utc().isoformat(), status, raw, matched, new,
             duplicates, notified, error, run_id),
        )
        self.conn.commit()

    def record_source_stats(self, run_id: int, stats: list[dict]) -> None:
        self.conn.executemany(
            """
            INSERT INTO source_stats (run_id, source, ok, job_count, error)
            VALUES (?,?,?,?,?)
            ON CONFLICT(run_id, source) DO UPDATE SET
                ok = excluded.ok, job_count = excluded.job_count, error = excluded.error
            """,
            [
                (run_id, s["source"], int(s["ok"]), s.get("count", 0), s.get("error"))
                for s in stats
            ],
        )
        self.conn.commit()

    # ── reads ────────────────────────────────────────────────────────────────

    def load_jobs(
        self,
        *,
        track: str | None = None,
        since: datetime | None = None,
        unnotified_only: bool = False,
        limit: int | None = None,
    ) -> list[Job]:
        sql = "SELECT * FROM jobs WHERE 1=1"
        params: list = []
        if track:
            sql += " AND track = ?"
            params.append(track)
        if since:
            sql += " AND first_seen_at >= ?"
            params.append(since.isoformat())
        if unnotified_only:
            sql += " AND notified_at IS NULL"
        sql += " ORDER BY first_seen_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [self._to_job(row) for row in self.conn.execute(sql, params)]

    def summary(self) -> dict:
        total = self.conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]
        by_track = {
            row["track"] or "(none)": row["n"]
            for row in self.conn.execute(
                "SELECT track, COUNT(*) AS n FROM jobs GROUP BY track ORDER BY n DESC"
            )
        }
        by_source = {
            row["source"]: row["n"]
            for row in self.conn.execute(
                "SELECT source, COUNT(*) AS n FROM jobs GROUP BY source ORDER BY n DESC LIMIT 15"
            )
        }
        runs = [dict(row) for row in self.conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT 10"
        )]
        notified = self.conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE notified_at IS NOT NULL"
        ).fetchone()["n"]
        return {
            "total_jobs": total,
            "notified": notified,
            "by_track": by_track,
            "by_source": by_source,
            "recent_runs": runs,
        }

    def reset(self) -> None:
        """Wipe job history. Run bookkeeping is kept as an audit trail."""
        self.conn.executescript("DELETE FROM jobs;")
        self.conn.commit()

    # ── migration off the old seen_jobs.json ─────────────────────────────────

    def import_legacy_seen(self, path: Path) -> int:
        """Seed the dedupe index from the v2 seen_jobs.json.

        Without this, the first run after the refactor would treat every
        previously-seen posting as brand new and blast several hundred stale
        jobs to Telegram.
        """
        if not path.exists():
            return 0
        try:
            fingerprints = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return 0
        if not isinstance(fingerprints, list):
            return 0

        now = now_utc().isoformat()
        rows = [
            (fp, "legacy", "(imported from seen_jobs.json)", "", "", "", "", "",
             None, 0, "[]", None, now, now, None)
            for fp in fingerprints
            if isinstance(fp, str)
        ]

        # Counted before/after rather than from rowcount: DO NOTHING makes
        # executemany's rowcount unreliable across SQLite versions.
        before = self.conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]
        self.conn.executemany(
            """
            INSERT INTO jobs (
                fingerprint, source, title, company, url, location,
                description, tags, track, score, hits, posted_at,
                first_seen_at, last_seen_at, first_run_id
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(fingerprint) DO NOTHING
            """,
            rows,
        )
        self.conn.commit()
        after = self.conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]
        return after - before

    # ── mapping ──────────────────────────────────────────────────────────────

    @staticmethod
    def _to_job(row: sqlite3.Row) -> Job:
        try:
            hits = json.loads(row["hits"]) or []
        except (json.JSONDecodeError, TypeError):
            hits = []
        return Job(
            source=row["source"],
            title=row["title"],
            company=row["company"],
            url=row["url"],
            location=row["location"],
            description=row["description"],
            tags=row["tags"],
            posted_at=parse_date(row["posted_at"]),
            track=row["track"],
            score=row["score"],
            hits=hits,
            fingerprint=row["fingerprint"],
        )
