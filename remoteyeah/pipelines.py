import json
import os
import sqlite3

from remoteyeah.dates import resolve_posted_date, utc_now
from remoteyeah.items import RemoteJobItem

STAGING_DB_PATH = os.getenv("STAGING_DB_PATH", "jobs_temp.db")

STAGING_SCHEMA = """
    CREATE TABLE scraped_jobs (
        job_id TEXT PRIMARY KEY,
        title TEXT,
        company TEXT,
        posted_date TEXT,
        date_source TEXT,
        posted_relative TEXT,
        job_url TEXT,
        locations TEXT,
        location_type TEXT,
        employment_types TEXT,
        description TEXT,
        skills TEXT,
        tags TEXT,
        scraped_date TEXT
    )
"""


class SQLitePipeline:
    """Stages scraped jobs in SQLite; SyncManager pushes them to Google Sheets when the crawl ends."""

    def __init__(self) -> None:
        self.conn: sqlite3.Connection | None = None
        self.db_path = STAGING_DB_PATH

    def open_spider(self) -> None:
        # Start every crawl from an empty staging table, so jobs left over from an earlier
        # (failed) sync are never re-synced with stale data.
        self.conn = sqlite3.connect(self.db_path)
        self.conn.execute("DROP TABLE IF EXISTS scraped_jobs")
        self.conn.execute(STAGING_SCHEMA)
        self.conn.commit()

    def process_item(self, item: RemoteJobItem) -> RemoteJobItem:
        now = utc_now()
        posted, source = resolve_posted_date(item.get("date_posted_iso"), item.get("posted_relative"), now)
        if self.conn:
            self.conn.execute(
                """
                INSERT OR IGNORE INTO scraped_jobs
                (job_id, title, company, posted_date, date_source, posted_relative, job_url, locations,
                 location_type, employment_types, description, skills, tags, scraped_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.get("job_id"),
                    item.get("title"),
                    item.get("company"),
                    posted.isoformat() if posted else "",
                    source,
                    item.get("posted_relative", ""),
                    item.get("job_url"),
                    json.dumps(item.get("locations") or []),
                    item.get("location_type", ""),
                    json.dumps(item.get("employment_types") or []),
                    item.get("description", ""),
                    json.dumps(item.get("skills") or []),
                    json.dumps(item.get("tags") or []),
                    now.date().isoformat(),
                ),
            )
            self.conn.commit()
        return item

    def close_spider(self) -> None:
        if self.conn:
            self.conn.close()
