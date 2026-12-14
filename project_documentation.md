# RolePulse — Project Documentation

A **Python-based job-scraping pipeline** that aggregates listings from 20+ job boards, enriches them with LLM-powered analysis, scores and filters by relevance, and delivers results via Telegram notifications, Google Sheets, CSV, and HTML reports.

---

## Table of Contents

1. [High-Level Architecture](#high-level-architecture)
2. [Project Structure](#project-structure)
3. [Data Models](#data-models)
4. [Configuration System](#configuration-system)
5. [Sources — Job Board Adapters](#sources--job-board-adapters)
6. [Providers — Multi-Source Orchestration](#providers--multi-source-orchestration)
7. [Domain Logic — Tracks, Scoring, Quality & Filters](#domain-logic--tracks-scoring-quality--filters)
8. [LLM Enrichment Pipeline](#llm-enrichment-pipeline)
9. [Storage Layer](#storage-layer)
10. [Exporters](#exporters)
11. [Notifications](#notifications)
12. [Pipeline Orchestration](#pipeline-orchestration)
13. [CLI Interface](#cli-interface)
14. [Deployment & Scheduling](#deployment--scheduling)
15. [Environment Variables Reference](#environment-variables-reference)
16. [Dependencies](#dependencies)

---

## High-Level Architecture

```mermaid
flowchart TB
    subgraph Sources["Sources (20+ Adapters)"]
        direction LR
        S1["Adzuna"]
        S2["Arbeitnow"]
        S3["ATS / ATS Extra"]
        S4["Djinni"]
        S5["FindWork"]
        S6["HackerNews"]
        S7["Himalayas"]
        S8["HN Freelance"]
        S9["Jobicy"]
        S10["LandingJobs"]
        S11["Reddit"]
        S12["RemoteOK"]
        S13["Remotive"]
        S14["TheMuse"]
        S15["USAJobs"]
        S16["WeWorkRemotely"]
        S17["WorkingNomads"]
    end

    subgraph Providers["Provider Layer"]
        direction LR
        P1["GenericProvider"]
        P2["TheirStackProvider"]
        PR["ProviderRunner"]
        PB["BudgetTracker"]
    end

    subgraph Domain["Domain Logic"]
        direction LR
        D1["Career Tracks"]
        D2["Scoring Engine"]
        D3["Quality Checks"]
        D4["Filters"]
    end

    subgraph LLM["LLM Enrichment"]
        direction LR
        L1["OpenAI Client"]
        L2["Job Enricher"]
        L3["CV Matcher"]
        L4["Cost Estimator"]
    end

    subgraph Storage["Storage"]
        DB["SQLite Database"]
        REPO["JobRepository"]
    end

    subgraph Export["Export & Notify"]
        E1["Google Sheets"]
        E2["CSV Export"]
        E3["HTML Report"]
        N1["Telegram Bot"]
    end

    YAML["providers.yaml"] --> Providers
    ENV[".env Config"] --> Config["Config Module"]
    Config --> Pipeline

    Sources --> Providers
    Providers --> Pipeline["Pipeline Orchestrator"]
    Pipeline --> Domain
    Pipeline --> LLM
    Pipeline --> Storage
    Pipeline --> Export
    Pipeline --> N1
```

---

## Project Structure

```
jobCrawler/
├── rolepulse/                       # Main Python package
│   ├── __init__.py                # Package init — version & public API
│   ├── __main__.py                # Entry point: python -m rolepulse
│   ├── cli.py                     # Typer-based CLI with 10+ commands
│   ├── config.py                  # Centralised configuration from .env
│   ├── models.py                  # Pydantic data models (Job, etc.)
│   ├── pipeline.py                # Main orchestration pipeline
│   ├── preflight.py               # Pre-run validation checks
│   ├── status.py                  # Status code enum + emoji mapping
│   │
│   ├── sources/                   # Job board adapters (20+ sources)
│   │   ├── __init__.py            # Source registry & factory
│   │   ├── base.py                # Abstract base class: JobSource
│   │   ├── http.py                # HTTP mixin with retry logic
│   │   ├── keyed.py               # API-key-required mixin
│   │   ├── discovery.py           # Auto-discovery of source modules
│   │   ├── adzuna.py              # Adzuna API adapter
│   │   ├── arbeitnow.py           # Arbeitnow API adapter
│   │   ├── ats.py                 # Generic ATS (Lever/Greenhouse)
│   │   ├── ats_extra.py           # Extended ATS (Ashby/Workable/BreezyHR)
│   │   ├── djinni.py              # Djinni.co adapter
│   │   ├── findwork.py            # FindWork.dev adapter
│   │   ├── hackernews.py          # HN "Who is Hiring?" threads
│   │   ├── himalayas.py           # Himalayas.app adapter
│   │   ├── hnfreelance.py         # HN Freelance threads
│   │   ├── jobicy.py              # Jobicy API adapter
│   │   ├── landingjobs.py         # Landing.jobs adapter
│   │   ├── reddit.py              # Reddit job subreddits
│   │   ├── remoteok.py            # RemoteOK API adapter
│   │   ├── remotive.py            # Remotive API adapter
│   │   ├── themuse.py             # TheMuse API adapter
│   │   ├── usajobs.py             # USAJobs API adapter
│   │   ├── weworkremotely.py       # WeWorkRemotely RSS adapter
│   │   └── workingnomads.py       # WorkingNomads API adapter
│   │
│   ├── providers/                 # Multi-source orchestration
│   │   ├── __init__.py            # Provider registry
│   │   ├── base.py                # Abstract BaseProvider
│   │   ├── config.py              # ProviderConfig from YAML
│   │   ├── generic.py             # GenericProvider implementation
│   │   ├── runner.py              # ProviderRunner — concurrent execution
│   │   ├── budget.py              # API call budget tracking
│   │   └── theirstack.py          # TheirStack.com provider
│   │
│   ├── domain/                    # Business logic
│   │   ├── __init__.py
│   │   ├── tracks.py              # Career tracks (Backend, Frontend, etc.)
│   │   ├── scoring.py             # Job relevance scoring engine
│   │   ├── quality.py             # Data quality validation
│   │   └── filters.py             # Post-scrape filtering rules
│   │
│   ├── llm/                       # LLM-powered enrichment
│   │   ├── __init__.py            # Public API
│   │   ├── client.py              # OpenAI API wrapper
│   │   ├── enrich.py              # Job enrichment engine
│   │   ├── cv.py                  # CV/resume matching
│   │   ├── estimate.py            # LLM cost estimation
│   │   └── prompts.py             # Prompt templates
│   │
│   ├── exporters/                 # Output formats
│   │   ├── __init__.py            # Exporter registry
│   │   ├── csv_export.py          # CSV file export
│   │   ├── google_sheets.py       # Google Sheets integration
│   │   └── html_export.py         # HTML report generation
│   │
│   ├── notifiers/                 # Notification channels
│   │   ├── __init__.py
│   │   └── telegram.py            # Telegram bot notifications
│   │
│   ├── storage/                   # Persistence layer
│   │   ├── __init__.py
│   │   ├── database.py            # SQLite connection management
│   │   └── repository.py          # Job CRUD & query operations
│   │
│   └── common/                    # Shared utilities
│       ├── __init__.py
│       ├── dates.py               # Date parsing & normalisation
│       └── text.py                # Text cleaning utilities
│
├── data/                          # Runtime data
│   └── jobs.db                    # SQLite database
├── credentials/                   # Google API credentials
├── cv/                            # CV/resume files
├── logs/                          # Application logs
├── output/                        # Generated reports
├── scripts/                       # Deployment scripts
├── systemd/                       # Systemd service/timer units
├── tests/                         # Test suite (7 modules)
├── providers.yaml                 # Provider configuration
├── .env / .env.example            # Environment configuration
├── pyproject.toml                 # Package metadata
├── requirements.txt               # Python dependencies
└── seen_jobs.json                 # Legacy dedup file
```

---

## Data Models

Defined in [`models.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/models.py):

### `Job` (Pydantic BaseModel)

The central data model flowing through the entire pipeline:

| Field | Type | Description |
|---|---|---|
| `id` | `str` | Unique job identifier (auto-generated UUID if not provided) |
| `title` | `str` | Job title |
| `company` | `str` | Company name |
| `location` | `str` | Job location |
| `url` | `str` | Application/listing URL |
| `source` | `str` | Source board name (e.g., `"remotive"`) |
| `description` | `str` | Full job description text |
| `date_posted` | `str \| None` | Posting date (normalised) |
| `salary` | `str \| None` | Salary range if available |
| `job_type` | `str \| None` | Employment type (Full-time, Contract, etc.) |
| `remote` | `bool` | Whether the job is remote |
| `tags` | `list[str]` | Technology/skill tags |
| `seniority` | `str \| None` | Seniority level |
| `track` | `str \| None` | Assigned career track |
| `score` | `float \| None` | Computed relevance score (0–100) |
| `quality_flags` | `list[str]` | Data quality issue flags |
| `llm_summary` | `str \| None` | LLM-generated summary |
| `llm_pros` | `list[str]` | LLM-identified advantages |
| `llm_cons` | `list[str]` | LLM-identified disadvantages |
| `llm_fit_score` | `float \| None` | LLM-assessed CV fit score |
| `llm_fit_reason` | `str \| None` | LLM explanation of fit |
| `provider` | `str \| None` | Provider that fetched this job |

### `RunStats`

Tracks pipeline run metrics: jobs fetched, enriched, exported, errors, duration, etc.

---

## Configuration System

Configuration is managed through [`config.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/config.py) which loads settings from environment variables (`.env` file via `python-dotenv`).

### Key configuration areas:

| Category | Key Variables | Description |
|---|---|---|
| **Database** | `DB_PATH` | SQLite database path (default: `data/jobs.db`) |
| **LLM** | `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_BASE_URL` | OpenAI or compatible API settings |
| **LLM Budget** | `LLM_BUDGET_DAILY_USD`, `LLM_MAX_JOBS_PER_RUN` | Cost control limits |
| **Telegram** | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_ENABLED` | Notification settings |
| **Google Sheets** | `GOOGLE_SHEET_ID`, `GOOGLE_CREDENTIALS_FILE` | Export to Google Sheets |
| **Scoring** | `SCORING_WEIGHTS`, `MIN_SCORE_THRESHOLD` | Job relevance scoring config |
| **Sources** | `ENABLED_SOURCES`, `DISABLED_SOURCES` | Source whitelist/blacklist |
| **API Keys** | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`, `FINDWORK_API_KEY`, `USAJOBS_API_KEY`, `THEIRSTACK_API_KEY`, etc. | Per-source API credentials |
| **Scraping** | `REQUEST_TIMEOUT`, `MAX_RETRIES`, `RATE_LIMIT_DELAY` | HTTP request settings |
| **CV** | `CV_FILE_PATH` | Path to user's CV for matching |
| **Tracks** | `CAREER_TRACKS` | JSON-encoded career track definitions |

---

## Sources — Job Board Adapters

All sources inherit from the abstract base class [`JobSource`](file:///home/behzad/Projects/jobCrawler/rolepulse/sources/base.py) and implement a `fetch(keywords, location, ...) -> list[Job]` method.

### Source Hierarchy

```mermaid
classDiagram
    class JobSource {
        <<abstract>>
        +name: str
        +fetch(keywords, location, ...) list~Job~
    }
    class HTTPMixin {
        +session: requests.Session
        +get(url, ...) Response
        +get_json(url, ...) dict
    }
    class KeyedSource {
        +api_key: str
        +requires_key: bool
    }

    JobSource <|-- HTTPMixin
    HTTPMixin <|-- KeyedSource
    HTTPMixin <|-- AdzunaSource
    HTTPMixin <|-- ArbeitnowSource
    HTTPMixin <|-- ATSSource
    HTTPMixin <|-- ATSExtraSource
    HTTPMixin <|-- DjinniSource
    KeyedSource <|-- FindWorkSource
    HTTPMixin <|-- HackerNewsSource
    HTTPMixin <|-- HimalayasSource
    HTTPMixin <|-- HNFreelanceSource
    HTTPMixin <|-- JobicySource
    HTTPMixin <|-- LandingJobsSource
    HTTPMixin <|-- RedditSource
    HTTPMixin <|-- RemoteOKSource
    HTTPMixin <|-- RemotiveSource
    HTTPMixin <|-- TheMuseSource
    KeyedSource <|-- USAJobsSource
    HTTPMixin <|-- WeWorkRemotelySource
    HTTPMixin <|-- WorkingNomadsSource
```

### Source Registry & Discovery

The [`discovery.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/sources/discovery.py) module auto-discovers source classes at import time by scanning the `sources/` package. The [`__init__.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/sources/__init__.py) exposes a `get_sources(config) -> list[JobSource]` factory that instantiates enabled sources based on config.

### Supported Sources

| Source | Type | Auth Required | Notes |
|---|---|---|---|
| **Adzuna** | REST API | ✅ `ADZUNA_APP_ID` + `ADZUNA_APP_KEY` | Multi-country support |
| **Arbeitnow** | REST API | ❌ | Remote jobs focus |
| **ATS (Lever/Greenhouse)** | Company career pages | ❌ | Scrapes ATS platforms directly |
| **ATS Extra (Ashby/Workable/BreezyHR)** | Company career pages | ❌ | Extended ATS support |
| **Djinni** | Web scraping | ❌ | Ukrainian tech job board |
| **FindWork** | REST API | ✅ `FINDWORK_API_KEY` | Developer jobs |
| **HackerNews** | API + scraping | ❌ | Monthly "Who is Hiring?" threads |
| **Himalayas** | REST API | ❌ | Remote job listings |
| **HN Freelance** | API + scraping | ❌ | "Seeking Freelancer" threads |
| **Jobicy** | REST API | ❌ | Remote job board |
| **Landing.jobs** | REST API | ❌ | European tech jobs |
| **Reddit** | REST API | ❌ | Job-related subreddits |
| **RemoteOK** | REST API | ❌ | Remote-only jobs |
| **Remotive** | REST API | ❌ | Remote tech jobs |
| **TheMuse** | REST API | ❌ | Company profiles + jobs |
| **USAJobs** | REST API | ✅ `USAJOBS_API_KEY` | US government jobs |
| **WeWorkRemotely** | RSS feed | ❌ | Remote job board |
| **WorkingNomads** | REST API | ❌ | Digital nomad jobs |
| **TheirStack** | REST API | ✅ `THEIRSTACK_API_KEY` | Company tech stack data |

---

## Providers — Multi-Source Orchestration

The providers layer ([`rolepulse/providers/`](file:///home/behzad/Projects/jobCrawler/rolepulse/providers)) orchestrates fetching jobs from multiple sources and manages configuration from [`providers.yaml`](file:///home/behzad/Projects/jobCrawler/providers.yaml).

### Key Components

- **[`BaseProvider`](file:///home/behzad/Projects/jobCrawler/rolepulse/providers/base.py)**: Abstract class defining the provider interface (`fetch_jobs() -> list[Job]`)
- **[`GenericProvider`](file:///home/behzad/Projects/jobCrawler/rolepulse/providers/generic.py)**: Default implementation that routes to configured sources, applies keyword/location search parameters, handles pagination, and applies basic deduplication
- **[`TheirStackProvider`](file:///home/behzad/Projects/jobCrawler/rolepulse/providers/theirstack.py)**: Specialised provider for TheirStack's company-tech-stack-based job search API
- **[`ProviderRunner`](file:///home/behzad/Projects/jobCrawler/rolepulse/providers/runner.py)**: Concurrent executor that runs multiple providers in parallel using `ThreadPoolExecutor`, aggregates results, and handles errors per-provider
- **[`BudgetTracker`](file:///home/behzad/Projects/jobCrawler/rolepulse/providers/budget.py)**: Monitors and enforces API call budgets across providers and sources to prevent runaway costs
- **[`ProviderConfig`](file:///home/behzad/Projects/jobCrawler/rolepulse/providers/config.py)**: Loads and validates provider definitions from `providers.yaml`

### `providers.yaml` Structure

```yaml
providers:
  - name: "backend-remote"
    source: "remotive"
    keywords: ["python", "backend", "django"]
    location: "remote"
    track: "backend"
    enabled: true
    max_results: 50

  - name: "frontend-eu"
    source: "adzuna"
    keywords: ["react", "frontend"]
    location: "europe"
    track: "frontend"
    enabled: true
```

---

## Domain Logic — Tracks, Scoring, Quality & Filters

### Career Tracks ([`tracks.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/domain/tracks.py))

Defines career tracks with associated keywords for automatic job classification:

| Track | Example Keywords |
|---|---|
| Backend | python, django, flask, fastapi, golang, node.js |
| Frontend | react, vue, angular, javascript, typescript |
| Full-Stack | full-stack, fullstack |
| DevOps/SRE | kubernetes, docker, terraform, ci/cd, sre |
| Data/ML | machine learning, data science, pytorch, tensorflow |
| Mobile | ios, android, swift, kotlin, react native |
| Security | cybersecurity, penetration testing, appsec |

Each track has **positive keywords** (boost score) and **negative keywords** (reduce score). Jobs are assigned to the best-matching track.

### Scoring Engine ([`scoring.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/domain/scoring.py))

Computes a **0–100 relevance score** for each job based on weighted factors:

| Factor | Weight | Description |
|---|---|---|
| Keyword match | Configurable | Title + description keyword overlap |
| Track alignment | Configurable | Match against user's target tracks |
| Seniority fit | Configurable | Matches preferred seniority levels |
| Remote preference | Configurable | Bonus for remote jobs if preferred |
| Recency | Configurable | Newer postings score higher |
| Company signals | Configurable | Known good/bad company lists |

### Quality Checks ([`quality.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/domain/quality.py))

Validates job data completeness and flags issues:

- Missing title, company, or URL
- Suspiciously short descriptions
- Duplicate detection
- Spam/scam indicators

### Filters ([`filters.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/domain/filters.py))

Post-scrape filtering to remove unwanted jobs:

- Minimum score threshold
- Excluded companies or keywords
- Location restrictions
- Already-seen job deduplication

---

## LLM Enrichment Pipeline

The LLM module ([`rolepulse/llm/`](file:///home/behzad/Projects/jobCrawler/rolepulse/llm)) uses OpenAI-compatible APIs to enhance job data.

### Components

| File | Purpose |
|---|---|
| [`client.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/llm/client.py) | OpenAI API wrapper with retry logic, rate limiting, and error handling. Supports custom `base_url` for alternative providers. |
| [`enrich.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/llm/enrich.py) | Main enrichment engine. Sends job descriptions to LLM for structured analysis. Extracts summary, pros/cons, seniority, required skills, and red flags. Processes jobs in batches with concurrency control. |
| [`cv.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/llm/cv.py) | CV/resume matching. Loads user's CV, compares against job requirements, and generates a fit score (0–100) with reasoning. |
| [`estimate.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/llm/estimate.py) | Cost estimation before running enrichment. Calculates expected token usage and USD cost based on job count and average description length. |
| [`prompts.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/llm/prompts.py) | Jinja2-style prompt templates for job analysis, CV matching, and structured output formatting. |

### Enrichment Flow

```mermaid
flowchart LR
    A["Raw Jobs"] --> B["Cost Estimate"]
    B --> C{"Within Budget?"}
    C -- Yes --> D["Batch Enrich"]
    C -- No --> E["Skip / Warn"]
    D --> F["LLM Analysis"]
    F --> G["Parse Structured Output"]
    G --> H["CV Match (optional)"]
    H --> I["Enriched Jobs"]
```

---

## Storage Layer

### Database ([`database.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/storage/database.py))

- **SQLite** backend via Python's built-in `sqlite3`
- Connection pooling and context manager pattern
- Automatic schema creation/migration on first run
- WAL mode for concurrent read access

### Repository ([`repository.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/storage/repository.py))

The `JobRepository` class provides the data access layer:

| Method | Description |
|---|---|
| `upsert_jobs(jobs)` | Insert or update jobs (dedup by URL) |
| `get_new_jobs(since)` | Fetch jobs added since a timestamp |
| `get_jobs_by_track(track)` | Filter jobs by career track |
| `get_jobs_by_source(source)` | Filter by source board |
| `search_jobs(query)` | Full-text search across title, company, description |
| `get_stats()` | Aggregate statistics (count by source, track, date) |
| `mark_seen(job_ids)` | Mark jobs as seen/notified |
| `get_unseen_jobs()` | Jobs not yet notified to user |
| `purge_old(days)` | Remove jobs older than N days |
| `export_all()` | Dump all jobs for export |

---

## Exporters

### Google Sheets ([`google_sheets.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/exporters/google_sheets.py))

- Uses Google Sheets API v4 via `gspread` + service account credentials
- Manages worksheet tabs per career track
- Supports incremental append (new jobs only) and full rebuild
- Formats cells: hyperlinks, conditional coloring by score, frozen headers
- Handles API rate limits with exponential backoff

### CSV Export ([`csv_export.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/exporters/csv_export.py))

- Exports to timestamped CSV files in `output/` directory
- Configurable columns and sort order
- Supports filtered exports (by track, score threshold, date range)

### HTML Report ([`html_export.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/exporters/html_export.py))

- Generates self-contained HTML reports with embedded CSS
- Sortable/filterable table view
- Color-coded scores and status badges
- Clickable job links

---

## Notifications

### Telegram Bot ([`telegram.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/notifiers/telegram.py))

- Sends formatted job summaries to a Telegram chat via Bot API
- Message formatting: title, company, location, score, track, URL
- Batched sending with rate-limit awareness (Telegram's 30 msg/sec limit)
- Supports "digest" mode (grouped summary) and "individual" mode (one message per job)
- Score-based emoji indicators (🟢 high / 🟡 medium / 🔴 low)
- Configurable minimum score threshold for notifications
- Silent mode support (no notification sound for low-priority jobs)

---

## Pipeline Orchestration

The [`pipeline.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/pipeline.py) module ties everything together:

```mermaid
flowchart TB
    A["🔍 Preflight Checks"] --> B["📡 Fetch Jobs via Providers"]
    B --> C["🧹 Quality Validation"]
    C --> D["🏷️ Track Assignment"]
    D --> E["📊 Score Computation"]
    E --> F["🔍 Filter by Threshold"]
    F --> G["💾 Store in Database"]
    G --> H["🤖 LLM Enrichment"]
    H --> I["📤 Export (Sheets/CSV/HTML)"]
    I --> J["📱 Telegram Notifications"]
    J --> K["📈 Run Statistics Summary"]
```

### Pipeline Steps in Detail

1. **Preflight** ([`preflight.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/preflight.py)): Validates config, checks API keys, tests database connectivity, verifies network access
2. **Fetch**: `ProviderRunner` executes all configured providers concurrently
3. **Quality**: Flags incomplete or suspect job data
4. **Track Assignment**: Classifies each job into a career track
5. **Scoring**: Computes relevance score based on weighted criteria
6. **Filtering**: Removes low-score jobs and applies exclusion rules
7. **Storage**: Upserts jobs into SQLite, handling deduplication
8. **LLM Enrichment**: Optionally sends jobs through AI analysis (budget-controlled)
9. **Export**: Writes to Google Sheets, CSV, and/or HTML
10. **Notify**: Sends new job alerts via Telegram
11. **Stats**: Logs run statistics (jobs found, new, enriched, exported, duration)

---

## CLI Interface

The CLI ([`cli.py`](file:///home/behzad/Projects/jobCrawler/rolepulse/cli.py)) is built with [Typer](https://typer.tiangolo.com/) and provides these commands:

| Command | Description |
|---|---|
| `rolepulse run` | Execute the full pipeline (fetch → enrich → export → notify) |
| `rolepulse fetch` | Only fetch jobs from sources (no enrichment/export) |
| `rolepulse enrich` | Run LLM enrichment on stored un-enriched jobs |
| `rolepulse export` | Export stored jobs to configured outputs |
| `rolepulse notify` | Send notifications for unseen jobs |
| `rolepulse stats` | Show database statistics |
| `rolepulse search <query>` | Search jobs by keyword |
| `rolepulse list-sources` | Show all available and enabled sources |
| `rolepulse list-providers` | Show configured providers from YAML |
| `rolepulse preflight` | Run configuration/connectivity checks |
| `rolepulse estimate` | Estimate LLM cost for pending enrichment |
| `rolepulse purge` | Remove old jobs (default: >90 days) |
| `rolepulse rebuild-sheet` | Full rebuild of Google Sheet from database |
| `rolepulse version` | Show version information |

### Usage

```bash
# Install as editable package
pip install -e .

# Run the full pipeline
rolepulse run

# Run with specific options
rolepulse run --tracks backend,devops --dry-run --verbose

# Fetch only, no enrichment
rolepulse fetch --sources remotive,adzuna

# Search stored jobs
rolepulse search "python senior remote"

# Check configuration
rolepulse preflight

# Estimate LLM costs
rolepulse estimate

# Run via module
python -m rolepulse run
```

---

## Deployment & Scheduling

### Systemd Timer (Recommended)

The project ships with systemd units for automated daily runs:

- [`rolepulse.service`](file:///home/behzad/Projects/jobCrawler/systemd/rolepulse.service): Oneshot service that runs the pipeline
- [`rolepulse.timer`](file:///home/behzad/Projects/jobCrawler/systemd/rolepulse.timer): Daily timer (default: 08:00 UTC)

### Deployment Scripts

| Script | Purpose |
|---|---|
| [`deploy_centos.sh`](file:///home/behzad/Projects/jobCrawler/scripts/deploy_centos.sh) | Full CentOS/RHEL deployment (Python install, venv setup, systemd config) |
| [`install_timer.sh`](file:///home/behzad/Projects/jobCrawler/scripts/install_timer.sh) | Installs systemd timer units |
| [`run_daily.sh`](file:///home/behzad/Projects/jobCrawler/scripts/run_daily.sh) | Manual daily run script with logging |

### Deployment Guide

Full deployment instructions are in [`DEPLOY.md`](file:///home/behzad/Projects/jobCrawler/DEPLOY.md).

---

## Environment Variables Reference

> See [`.env.example`](file:///home/behzad/Projects/jobCrawler/.env.example) for all available settings with defaults.

### Core Settings

| Variable | Required | Default | Description |
|---|---|---|---|
| `DB_PATH` | No | `data/jobs.db` | SQLite database path |
| `LOG_LEVEL` | No | `INFO` | Logging verbosity |
| `LOG_FILE` | No | `logs/rolepulse.log` | Log file path |
| `DRY_RUN` | No | `false` | Skip writes (testing) |

### LLM Configuration

| Variable | Required | Default | Description |
|---|---|---|---|
| `OPENAI_API_KEY` | For enrichment | — | OpenAI or compatible API key |
| `OPENAI_MODEL` | No | `gpt-4o-mini` | Model to use |
| `OPENAI_BASE_URL` | No | OpenAI default | Custom endpoint URL |
| `LLM_ENABLED` | No | `true` | Enable/disable LLM enrichment |
| `LLM_BUDGET_DAILY_USD` | No | `1.00` | Daily cost cap |
| `LLM_MAX_JOBS_PER_RUN` | No | `50` | Max jobs to enrich per run |
| `LLM_BATCH_SIZE` | No | `5` | Concurrent LLM requests |

### Notifications

| Variable | Required | Default | Description |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | For Telegram | — | Bot token from BotFather |
| `TELEGRAM_CHAT_ID` | For Telegram | — | Target chat/channel ID |
| `TELEGRAM_ENABLED` | No | `false` | Enable Telegram notifications |
| `TELEGRAM_MIN_SCORE` | No | `30` | Minimum score to notify |

### Google Sheets

| Variable | Required | Default | Description |
|---|---|---|---|
| `GOOGLE_SHEET_ID` | For Sheets | — | Spreadsheet ID from URL |
| `GOOGLE_CREDENTIALS_FILE` | For Sheets | `credentials/service_account.json` | Service account JSON |
| `SHEETS_ENABLED` | No | `false` | Enable Sheets export |

### Source API Keys

| Variable | Required For |
|---|---|
| `ADZUNA_APP_ID` + `ADZUNA_APP_KEY` | Adzuna source |
| `FINDWORK_API_KEY` | FindWork source |
| `USAJOBS_API_KEY` + `USAJOBS_EMAIL` | USAJobs source |
| `THEIRSTACK_API_KEY` | TheirStack provider |
| `REDDIT_CLIENT_ID` + `REDDIT_CLIENT_SECRET` | Reddit source |

---

## Dependencies

From [`requirements.txt`](file:///home/behzad/Projects/jobCrawler/requirements.txt):

| Package | Purpose |
|---|---|
| `requests` | HTTP client for API calls |
| `beautifulsoup4` | HTML parsing (HN, ATS scraping) |
| `pydantic` | Data validation and models |
| `python-dotenv` | .env file loading |
| `typer[all]` | CLI framework |
| `rich` | Terminal formatting and tables |
| `openai` | LLM API client |
| `gspread` | Google Sheets API |
| `google-auth` | Google API authentication |
| `feedparser` | RSS feed parsing (WeWorkRemotely) |
| `jinja2` | Template engine (prompts, HTML reports) |
| `tiktoken` | Token counting for cost estimation |

### Package Info ([`pyproject.toml`](file:///home/behzad/Projects/jobCrawler/pyproject.toml))

- **Name**: `rolepulse`
- **Python**: `>=3.11`
- **Entry point**: `rolepulse = rolepulse.cli:app`
- **Install**: `pip install -e .`
