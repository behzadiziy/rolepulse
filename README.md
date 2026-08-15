# RemoteYeah Job Scraper & Automated Pipeline

An automated data pipeline and web scraper built with **Scrapy**, **SQLite**, and **Google Sheets API** that monitors and extracts remote tech jobs from [remoteyeah.com](https://remoteyeah.com), categorizes them into dedicated tabs, calculates dynamic job ages, and manages application statuses.

---

## 🌟 Key Features

* **Incremental & Early-Stopping Scraper**: Automatically checks for existing jobs in Google Sheets and stops pagination once previously recorded jobs are reached, making hourly/2-hour runs lightweight and fast.
* **Multi-Category Sync**: Routes jobs to category tabs: `Magento`, `PHP/Laravel`, `DevOps`, and `AI`.
* **Dynamic Job Age Formulas**: Injects live Google Sheets formulas (`=IF(D{row}="", ...)`), updating job age automatically every day.
* **Application Tracker**: Native Google Sheets dropdown (`status`) and free-text (`note`) columns for recruiter workflows.
* **Deduplication**: $O(1)$ lookup set verification prevents duplicate job entries.
* **Telegram Alerts**: Dispatches execution summaries only when new jobs are added.

---

## 📁 Project Structure

```
.
├── remoteyeah/
│   ├── spiders/
│   │   └── remoteyeah_spider.py  # Scrapy spider with incremental crawl logic
│   ├── items.py                  # RemoteJobItem data schema
│   ├── pipelines.py              # SQLite staging pipeline & date parsing
│   ├── settings.py               # Scrapy global settings
│   └── sync_manager.py           # Google Sheets sync, deduplication & Telegram alerts
├── setup_sheets.py               # 1-click Google Sheet tab & header initializer
├── sheet_template.csv            # Reference column structure
├── server.md                     # Production deployment & Cron guide
├── scrapy.cfg                    # Scrapy project configuration
├── .env.example                  # Environment variables template
└── .gitignore                    # Secrets & build ignores
```

---

## 🚀 Getting Started

### 1. Installation

Clone repository and install dependencies using Python virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install scrapy gspread python-dotenv requests dateparser
```

### 2. Configuration

Copy `.env.example` to `.env`:

```bash
cp .env.example .env
```

Fill in your configuration:
* `TARGET_ROLES`: Comma-separated target keywords (e.g., `Magento, PHP, Laravel, DevOps Engineer, AI Automation`).
* `EXECUTION_MODE`: `HOURLY` (for recurring cron) or `BACKFILL` (for full historical scraping).
* `GSPREAD_SHEET_NAME`: Name of your Google Spreadsheet (default: `RemoteYeahJobs`).
* Place your Google Cloud Service Account key in `credentials.json` and share your Google Sheet with the service account email.

### 3. Initialize Google Sheet

Run the setup script to automatically create and style the 4 tabs with formatted headers and dropdown validation:

```bash
python setup_sheets.py
```

### 4. Run Scraper

```bash
scrapy crawl remoteyeah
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
