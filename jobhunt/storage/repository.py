"""All database access lives here — the rest of the app never writes SQL.

The repository is what makes duplicate suppression durable: `partition`
splits a freshly-scraped batch into jobs never seen before and jobs already
on record, and only the former ever reach the exporters or Telegram.
"""

import json
import sqlite3
from datetime import datetime, timedelta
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

    def known_urls(self, source: str | None = None) -> set[str]:
        """Return non-empty stored job URLs, optionally filtered by source name."""
        if source:
            rows = self.conn.execute(
                "SELECT url FROM jobs WHERE url != '' AND source = ?", (source,)
            )
        else:
            rows = self.conn.execute("SELECT url FROM jobs WHERE url != ''")
        return {row["url"] for row in rows}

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

    # ── discovered ATS boards ────────────────────────────────────────────────

    def known_ats_boards(self) -> set:
        """Every (provider, token) on record, retired ones included.

        Discovery subtracts this set from its candidates, so a retired board
        is never re-proposed — which is the whole reason the row is kept.
        """
        return {
            (row["provider"], row["token"])
            for row in self.conn.execute("SELECT provider, token FROM ats_boards")
        }

    def active_ats_boards(self) -> list:
        return [
            (row["provider"], row["token"])
            for row in self.conn.execute(
                "SELECT provider, token FROM ats_boards WHERE status = 'active' "
                "ORDER BY provider, token"
            )
        ]

    def add_ats_boards(self, boards: list, found_via: str = "") -> int:
        """Record confirmed boards. Returns how many were genuinely new."""
        if not boards:
            return 0
        now = now_utc().isoformat()
        before = self._ats_count()
        self.conn.executemany(
            """
            INSERT INTO ats_boards (provider, token, first_seen, last_success, found_via)
            VALUES (?,?,?,?,?)
            ON CONFLICT(provider, token) DO UPDATE SET last_success = excluded.last_success
            """,
            [(provider, token, now, now, found_via) for provider, token in boards],
        )
        self.conn.commit()
        return self._ats_count() - before

    def record_ats_matches(self, counts: dict) -> None:
        """Credit each board with the scored matches it produced this run.

        This is the number retirement is judged on: a board that keeps
        answering but never produces anything you would apply to is costing a
        request a day for nothing.
        """
        if not counts:
            return
        now = now_utc().isoformat()
        self.conn.executemany(
            """
            UPDATE ats_boards
               SET matches_produced = matches_produced + ?, last_success = ?
             WHERE provider = ? AND token = ?
            """,
            [(n, now, provider, token) for (provider, token), n in counts.items() if n],
        )
        self.conn.commit()

    def retire_stale_ats_boards(self, after_days: int = 30) -> list:
        """Stop polling boards that have earned nothing since they were found."""
        cutoff = (now_utc() - timedelta(days=after_days)).isoformat()
        stale = [
            (row["provider"], row["token"])
            for row in self.conn.execute(
                "SELECT provider, token FROM ats_boards "
                "WHERE status = 'active' AND matches_produced = 0 AND first_seen < ?",
                (cutoff,),
            )
        ]
        if stale:
            now = now_utc().isoformat()
            self.conn.executemany(
                "UPDATE ats_boards SET status = 'retired', retired_at = ? "
                "WHERE provider = ? AND token = ?",
                [(now, provider, token) for provider, token in stale],
            )
            self.conn.commit()
        return stale

    def ats_board_rows(self) -> list:
        return [dict(row) for row in self.conn.execute(
            "SELECT * FROM ats_boards ORDER BY status, matches_produced DESC, provider, token"
        )]

    def _ats_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM ats_boards").fetchone()["n"]

    # ── LLM cache and spend ledger ───────────────────────────────────────────

    def llm_cache_get(self, key: str) -> "dict | None":
        row = self.conn.execute(
            "SELECT result FROM llm_cache WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row["result"])
        except (json.JSONDecodeError, TypeError):
            # A corrupt row is worth one re-ask, not a crash.
            return None

    def llm_cache_put(self, key: str, fingerprint: str, model: str,
                      prompt_version: int, task: str, result: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO llm_cache
                (key, fingerprint, model, prompt_version, task, result, created_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET result = excluded.result
            """,
            (key, fingerprint, model, prompt_version, task,
             json.dumps(result), now_utc().isoformat()),
        )
        self.conn.commit()

    def llm_cache_size(self, model: str = "", prompt_version: "int | None" = None) -> int:
        sql = "SELECT COUNT(*) AS n FROM llm_cache WHERE 1=1"
        params: list = []
        if model:
            sql += " AND model = ?"
            params.append(model)
        if prompt_version is not None:
            sql += " AND prompt_version = ?"
            params.append(prompt_version)
        return self.conn.execute(sql, params).fetchone()["n"]

    def record_llm_call(self, *, model: str, task: str, batch_size: int,
                        prompt_tokens: int, completion_tokens: int, cost: float,
                        ok: bool = True, error: "str | None" = None) -> None:
        now = now_utc()
        self.conn.execute(
            """
            INSERT INTO llm_calls (created_at, day, model, task, batch_size,
                prompt_tokens, completion_tokens, cost_usd, ok, error)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (now.isoformat(), now.date().isoformat(), model, task, batch_size,
             prompt_tokens, completion_tokens, cost, int(ok), error),
        )
        self.conn.commit()

    def llm_spend_today(self) -> float:
        """Today's spend in USD, UTC. The cap is enforced against this."""
        row = self.conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS spend FROM llm_calls WHERE day = ?",
            (now_utc().date().isoformat(),),
        ).fetchone()
        return float(row["spend"])

    def llm_spend_summary(self, days: int = 7) -> list:
        return [dict(row) for row in self.conn.execute(
            """
            SELECT day, COUNT(*) AS requests, SUM(batch_size) AS jobs,
                   SUM(prompt_tokens) AS prompt_tokens,
                   SUM(completion_tokens) AS completion_tokens,
                   SUM(cost_usd) AS cost,
                   SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS failures
              FROM llm_calls GROUP BY day ORDER BY day DESC LIMIT ?
            """,
            (days,),
        )]

    # ── third-party provider budgets ─────────────────────────────────────────

    @staticmethod
    def _month() -> str:
        return now_utc().strftime("%Y-%m")

    def provider_credits_used(self, provider: str, month: str = "") -> int:
        row = self.conn.execute(
            "SELECT credits FROM provider_usage WHERE provider = ? AND month = ?",
            (provider, month or self._month()),
        ).fetchone()
        return int(row["credits"]) if row else 0

    def record_provider_usage(self, provider: str, credits: int = 0,
                              requests: int = 1) -> None:
        """Add to this month's tally. Called after every attempt, successful
        or not — a refused request still consumed a request."""
        self.conn.execute(
            """
            INSERT INTO provider_usage (provider, month, credits, requests, updated_at)
            VALUES (?,?,?,?,?)
            ON CONFLICT(provider, month) DO UPDATE SET
                credits    = provider_usage.credits + excluded.credits,
                requests   = provider_usage.requests + excluded.requests,
                updated_at = excluded.updated_at
            """,
            (provider, self._month(), int(credits), int(requests),
             now_utc().isoformat()),
        )
        self.conn.commit()

    def provider_usage_rows(self, months: int = 3) -> list:
        return [dict(row) for row in self.conn.execute(
            "SELECT * FROM provider_usage ORDER BY month DESC, provider LIMIT ?",
            (months * 12,),
        )]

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
