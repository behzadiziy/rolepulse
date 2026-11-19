# RemoteYeah Job Scraper & Automated Pipeline

An automated data pipeline and web scraper built with **Scrapy**, **SQLite**, and **Google Sheets API** that monitors and extracts remote tech jobs from [remoteyeah.com](https://remoteyeah.com), filters them, categorizes them into dedicated tabs, calculates dynamic job ages, archives stale rows, and manages application statuses.

---

## 🌟 Key Features

* **Incremental & Early-Stopping Scraper**: Stops paginating a category once it reaches a job already recorded in any tab (category tabs, `Archive`, `Excluded`), making hourly/2-hour runs lightweight.
* **Accurate data from structured markup**: Each job page's schema.org `JobPosting` JSON-LD supplies the exact posting date, location requirements, employment type, company and description. The visible "Posted 3 weeks ago" text is only a fallback.
* **Filtering** (see rules below), with every rejected job and its reason written to the `Excluded` tab.
* **Multi-Category Sync**: Routes jobs to `Magento`, `PHP/Laravel`, `DevOps`, and `AI` by whole-word matches in the title and skills.
* **Archive instead of delete**: Rows older than 30 days, and older duplicate copies, are moved to the `Archive` tab. Rows with status **Applied** are never moved or changed.
* **Dynamic Job Age Formulas**: Each row's `job_age` formula reads the date from its own row, so it stays correct after rows are moved.
* **Application Tracker**: Google Sheets dropdown (`status`) and free-text (`note`) columns.
* **Dry run**: See exactly what a sync would do, as CSV files, before anything is written.
* **Telegram Alerts**: Sent only when new jobs are added.

---

## 🧹 Filtering Rules

A job is added only if **all** of these hold:

| # | Rule | Kept | Excluded |
|---|------|------|----------|
| 1 | **Location** | Fully remote, open to `United States`, `Worldwide`, `Anywhere` or `North America` (lists that also include other countries, e.g. US + Canada, are kept) | Other regions only (LatAm, Canada, Europe, India…); a non-US region in the title ("- LATAM", "(UK)"); hybrid / on-site / in-office wording (unless "or fully remote" / "remote/hybrid" is offered); limited to US states that leave out Illinois, or "cannot hire in Illinois" |
| 2 | **Language** | English-only requirements; other languages described as "a plus" / "nice to have" | Fluency / native / C1 / "required" in any other language, "German speaking" in the title, or a description written in French / Spanish / German / Portuguese |
| 3 | **Employment type** | Full-time, contract, or not stated | W2 / W-2 (unless 1099/C2C is also offered), direct hire, permanent hire / permanent position, "full-time employee", "as an employee" |
| 4 | **Age** | Posted within 30 days | Older than 30 days, or the posting date can't be determined |
| 5 | **Duplicates** | Newest copy of each company + title | Older copies (RemoteYeah's `-7`, `-14`… URLs); a copy of a job you already marked Applied |

If a newer copy of a job already in a tab is found, that row's job data is refreshed in place (status and note are kept), unless its status is Applied.

The rules live in `remoteyeah/filters.py` and are covered by `tests/test_filters.py`.

---

## 📑 Sheet Tabs

| Tab | Contents |
|-----|----------|
| `Magento`, `PHP/Laravel`, `DevOps`, `AI` | Active jobs: `job_id, title, company, posted_date, job_age, job_url, tags, scraped_date, status, note` |
| `Archive` | Rows moved out of the category tabs, with `source_tab, archived_date, archive_reason` added |
| `Excluded` | Jobs the filters rejected: `job_id, title, company, posted_date, job_url, location, employment_type, excluded_reason, scraped_date` |

`Archive` and `Excluded` are created automatically on the first sync (or by `setup_sheets.py`).

### Deleting old jobs automatically

By default, jobs older than 30 days are **moved** to `Archive`. To **delete** them on every run instead, set in `.env`:

```ini
OLD_JOBS_ACTION=delete
DELETE_APPLIED=0              # 1 = also delete old jobs marked "Applied"
DELETED_JOBS_LOG=deleted_jobs.csv
```

Each run then deletes jobs posted more than 30 days ago from every tab (job tabs, `Archive`, `Excluded`). Every deleted row is first appended to `deleted_jobs.csv` on the server, so it can be recovered. Older duplicate copies are still moved to `Archive`, and deleted there once they are 30 days old.

---

## 📁 Project Structure

```
.
├── remoteyeah/
│   ├── spiders/
│   │   └── remoteyeah_spider.py  # Scrapy spider with incremental crawl logic
│   ├── extract.py                # Job page parsing (JSON-LD first, HTML fallback)
│   ├── dates.py                  # Exact / relative / sheet date parsing
│   ├── filters.py                # Location, language, employment, age, duplicate & category rules
│   ├── items.py                  # RemoteJobItem data schema
│   ├── pipelines.py              # SQLite staging pipeline
│   ├── settings.py               # Scrapy global settings
│   └── sync_manager.py           # Google Sheets sync, archive, exclusions & Telegram alerts
├── tests/                        # pytest suite (filters, extraction, sync against a fake sheet)
├── setup_sheets.py               # Google Sheet tab, header & dropdown initializer
├── sheet_template.csv            # Reference column structure
├── server.md                     # Production deployment & Cron guide
├── scrapy.cfg                    # Scrapy project configuration
├── .env.example                  # Environment variables template
└── .gitignore                    # Secrets & build ignores
```

---

## 🚀 Getting Started

### 1. Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install scrapy scrapy-impersonate gspread python-dotenv requests
pip install pytest   # optional, for the test suite
```

### 2. Configuration

```bash
cp .env.example .env
```

Fill in your configuration:
* `TARGET_ROLES`: Comma-separated RemoteYeah categories. Each becomes `https://remoteyeah.com/remote-<role>-jobs`, so it must be a real category page: `DevOps Engineer`, `PHP`, `Laravel` and `Machine Learning` exist, while `Magento`, `DevOps` and `AI Automation` redirect to the homepage. A role without a page is logged as an error.
* `EXECUTION_MODE`: `HOURLY` / `DAILY` (stop at already-saved jobs) or `BACKFILL` / `FULL` (crawl every page).
* `GSPREAD_SHEET_NAME`: Name of your Google Spreadsheet (default: `RemoteYeahJobs`).
* Place your Google Cloud Service Account key in `credentials.json` and share your Google Sheet with the service account email.

### 3. Initialize Google Sheet

```bash
python setup_sheets.py
```

### 4. Run Scraper

```bash
scrapy crawl remoteyeah
```

### 5. Dry run (recommended after changing filters)

```bash
# Crawl, then only report what the sync would do (CSV files in ./sync_report/)
SYNC_DRY_RUN=1 scrapy crawl remoteyeah

# Or re-plan from the last staged crawl / archive stale rows without crawling
python -m remoteyeah.sync_manager --dry-run
python -m remoteyeah.sync_manager            # apply for real
```

### 6. Tests

```bash
python -m pytest
```

---

## ⏰ Cron Automation

To run the scraper automatically every 2 hours:

```bash
crontab -e
```

Add:
```bash
0 */2 * * * cd /path/to/remoteyeah && source .venv/bin/activate && scrapy crawl remoteyeah >> scraper.log 2>&1
```

See [server.md](server.md) for full server setup details.
