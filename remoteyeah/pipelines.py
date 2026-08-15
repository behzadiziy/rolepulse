import sqlite3
import json
import dateparser
from datetime import datetime, timezone
from remoteyeah.items import RemoteJobItem
from typing import Any

class SQLitePipeline:
    def __init__(self) -> None:
        self.conn: sqlite3.Connection | None = None
        self.cursor: sqlite3.Cursor | None = None
        self.db_path = 'jobs_temp.db'

    def open_spider(self, spider: Any) -> None:
        """Initialize SQLite DB connection and create table."""
        self.conn = sqlite3.connect(self.db_path)
        self.cursor = self.conn.cursor()
        
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS scraped_jobs (
                job_id TEXT PRIMARY KEY,
                title TEXT,
                company TEXT,
                posted_date TEXT,
                job_age TEXT,
                job_url TEXT,
                tags TEXT,
                scraped_date TEXT
            )
        ''')
        self.conn.commit()

    def process_item(self, item: RemoteJobItem, spider: Any) -> RemoteJobItem:
        """Parse the date and save locally."""
        raw_date = str(item.get('posted_date', ''))
        job_age = str(item.get('job_age', raw_date))
        
        # Parse relative date (e.g., "12 hours ago") to absolute YYYY-MM-DD
        parsed_date = dateparser.parse(raw_date)
        if parsed_date:
            formatted_date = parsed_date.strftime('%Y-%m-%d')
        else:
            # Fallback to today if string is completely unparseable
            formatted_date = datetime.now(timezone.utc).strftime('%Y-%m-%d')

        # Convert tags list to a JSON string for SQLite storage
        tags = item.get('tags', [])
        tags_str = json.dumps(tags) if isinstance(tags, list) else str(tags)
        
        scraped_date = datetime.now(timezone.utc).strftime('%Y-%m-%d')

        # INSERT OR IGNORE protects against duplicates being scraped during the same session
        if self.cursor and self.conn:
            self.cursor.execute('''
                INSERT OR IGNORE INTO scraped_jobs 
                (job_id, title, company, posted_date, job_age, job_url, tags, scraped_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                item.get('job_id'), 
                item.get('title'), 
                item.get('company'), 
                formatted_date, 
                job_age,
                item.get('job_url'), 
                tags_str, 
                scraped_date
            ))
            self.conn.commit()
            
        return item

    def close_spider(self, spider: Any) -> None:
        """Close DB connection."""
        if self.conn:
            self.conn.close()