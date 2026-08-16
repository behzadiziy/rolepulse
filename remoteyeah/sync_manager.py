import os
import sqlite3
import gspread
import json
import requests
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Tuple

class SyncManager:
    def __init__(self) -> None:
        self.db_path = 'jobs_temp.db'
        self.credentials_file = os.getenv("GSPREAD_CREDENTIALS_FILE", "credentials.json")
        self.sheet_name = os.getenv("GSPREAD_SHEET_NAME", "RemoteYeahJobs")
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        raw_chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
        self.chat_ids = [cid.strip() for cid in raw_chat_id.replace(";", ",").split(",") if cid.strip()]
        
        # Core Mapping: Keywords in Job Title/Tags -> Target Worksheet Tab Name
        self.category_mapping = {
            "Magento": ["magento"],
            "PHP/Laravel": ["php", "laravel"],
            "DevOps": ["devops"],
            "AI": ["ai", "ai automation", "artificial intelligence", "machine learning"]
        }
        
    def get_existing_job_ids(self) -> set:
        """Fetch all existing Job IDs across all worksheets in the Google Spreadsheet."""
        existing_ids: set = set()
        if not os.path.exists(self.credentials_file):
            print(f"WARNING: Credentials file '{self.credentials_file}' not found.")
            return existing_ids

        try:
            gc = gspread.service_account(filename=self.credentials_file)
            spreadsheet = gc.open(self.sheet_name)
            for worksheet in spreadsheet.worksheets():
                col_values = worksheet.col_values(1)
                for val in col_values:
                    val_str = str(val).strip()
                    if val_str and val_str.lower() != "job_id":
                        existing_ids.add(val_str)
        except Exception as e:
            print(f"WARNING: Could not fetch existing Job IDs from Google Sheets: {e}")

        return existing_ids

    def run(self) -> None:
        jobs = self._fetch_all_jobs()
        if not jobs:
            print("No jobs found in local SQLite database.")
            return

        try:
            gc = gspread.service_account(filename=self.credentials_file)
            spreadsheet = gc.open(self.sheet_name)
        except Exception as e:
            print(f"CRITICAL: Failed to connect to Google Sheets: {e}")
            return

        summary: Dict[str, int] = {}
        cutoff_date = datetime.now(timezone.utc).date() - timedelta(days=90)

        # Sync Categorized Jobs strictly to their specific tabs
        for tab_name, keywords in self.category_mapping.items():
            category_jobs = []
            for job in jobs:
                # Job Tuple: (id, title, company, posted_date, job_age, url, tags, scraped_date)
                # 1. Skip jobs older than 3 months (90 days)
                posted_date_str = str(job[3]).strip()
                try:
                    p_date = datetime.strptime(posted_date_str, '%Y-%m-%d').date()
                    if p_date < cutoff_date:
                        continue
                except Exception:
                    pass

                title_lower = str(job[1]).lower()
                tags_lower = str(job[6]).lower()
                
                # If ANY of the target keywords exist in the title or tags, route it to this tab
                if any(kw in title_lower or kw in tags_lower for kw in keywords):
                    category_jobs.append(job)
            
            if category_jobs:
                summary[tab_name] = self._sync_tab(spreadsheet, tab_name, category_jobs)
            else:
                summary[tab_name] = 0

        self._send_telegram_alert(summary)
        
    def _fetch_all_jobs(self) -> List[Tuple]:
        """Fetch everything from local DB."""
        if not os.path.exists(self.db_path):
            return []
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        try:
            cursor.execute('SELECT * FROM scraped_jobs')
            jobs = cursor.fetchall()
        except sqlite3.OperationalError:
            jobs = []
            
        conn.close()
        return jobs

    def _sync_tab(self, spreadsheet: gspread.Spreadsheet, tab_name: str, jobs: List[Tuple]) -> int:
        """Fetch existing IDs, filter new jobs, and bulk append to the specific tab."""
        try:
            worksheet = spreadsheet.worksheet(tab_name)
        except gspread.exceptions.WorksheetNotFound:
            print(f"WARNING: Tab '{tab_name}' not found in Google Sheets. Please create it. Skipping.")
            return 0

        # O(1) Lookup Set for Deduplication & Row Counter
        col1_values = worksheet.col_values(1)
        existing_ids = set(col1_values)
        current_row_count = len(col1_values)
        
        new_rows = []
        for job in jobs:
            job_id = job[0]
            if job_id not in existing_ids:
                # Determine the exact Google Sheet row number for the dynamic formula
                target_row_num = current_row_count + len(new_rows) + 1
                
                # Dynamic formula calculated live from Column D (posted_date)
                job_age_formula = f'=IF(D{target_row_num}="", "", IF(TODAY()-D{target_row_num}=0, "Today (<24h)", IF(TODAY()-D{target_row_num}=1, "1 day ago", (TODAY()-D{target_row_num}) & " days ago")))'
                
                # Format Tags back from SQLite JSON String (index 6)
                try:
                    tags_list = json.loads(job[6])
                    clean_tags = ", ".join(tags_list)
                except Exception:
                    clean_tags = str(job[6])

                # Construct Row EXACTLY matching columns A-J:
                # [job_id, title, company, posted_date, job_age_formula, job_url, tags, scraped_date, status, note]
                row = [job[0], job[1], job[2], job[3], job_age_formula, job[5], clean_tags, job[7], 'Not Applied', '']
                new_rows.append(row)
                existing_ids.add(job_id) # Prevent duplicate adds in same batch

        # Batch Append with USER_ENTERED so Google Sheets executes the formula live
        if new_rows:
            worksheet.append_rows(new_rows, value_input_option='USER_ENTERED')
            print(f"Appended {len(new_rows)} rows with dynamic age formulas to tab '{tab_name}'.")
            
        return len(new_rows)

    def _send_telegram_alert(self, summary: Dict[str, int]) -> None:
        """Send summary alerts to all configured Telegram chat IDs if new jobs were added."""
        if not self.bot_token or not self.chat_ids or self.bot_token == "your_telegram_bot_token":
            return

        # Sum up all successful categorizations
        total_categorized_jobs = sum(summary.values())
        
        # In recurring mode, skip sending empty notifications if no new jobs were added
        if total_categorized_jobs == 0:
            print("Batch Sync completed with 0 new jobs. Skipping Telegram alert.")
            return

        text = (
            f"📊 *RemoteYeah Batch Sync Complete*\n\n"
            f"✅ *New Categorized Jobs Added:* {total_categorized_jobs}\n\n"
            f"*Routing Summary:*\n"
        )
        
        for tab, count in summary.items():
            text += f"• `{tab}`: +{count} jobs\n"

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        for cid in self.chat_ids:
            try:
                requests.post(url, json={"chat_id": cid, "text": text, "parse_mode": "Markdown"}, timeout=10)
                print(f"Sent Telegram alert to chat_id: {cid}")
            except Exception as e:
                print(f"Failed to send Telegram alert to {cid}: {e}")