# jobhunt

Multi-track job aggregator. Watches 17 job boards (including RemoteYeah) plus every company ATS
board it discovers for itself, scores every posting
against four career tracks, stores what it has seen in SQLite so nothing is
ever reported twice, and pushes a CSV of the new matches to Telegram once a
day.

Tracks, in priority order: **Magento 2 / Adobe Commerce** → **PHP / Laravel** →
**AI Automation** → **DevOps**.

---

## Quick start

Requires **Python 3.10+** and **SQLite 3.24+**.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env        # then fill in Telegram + Google Sheet values
.venv/bin/python -m jobhunt doctor    # checks every integration at once
.venv/bin/python -m jobhunt run
```

Open `output/jobs.html` for the readable report.

Deploying to a server? See **[DEPLOY.md](DEPLOY.md)** — CentOS/Rocky/Alma
instructions, systemd hardening, and the two enterprise-Linux gotchas
(old Python, old SQLite).

---

## Architecture

Strictly layered — each layer only imports from the ones above it, so the
scoring rules can be tested without touching the network and a new job board
can be added without opening any other file.

```
jobhunt/
├── domain/            pure rules, zero I/O — the tuning surface
│   ├── tracks.py        tracks, keyword weights, exclusions, region locks
│   ├── filters.py       hard include/exclude gates
│   └── scoring.py       scoring, age decay, ranking, fingerprints
├── models.py          the Job record that flows through every stage
├── sources/           inbound adapters — one file per board, all return Jobs
│   ├── base.py          the Source contract
│   ├── http.py          shared session: headers, timeouts, retries
│   ├── keyed.py         base for boards needing a free API key
│   ├── remoteok.py  remotive.py  arbeitnow.py  jobicy.py  himalayas.py
│   ├── weworkremotely.py  djinni.py  hackernews.py
│   ├── themuse.py  workingnomads.py  landingjobs.py  reddit.py
│   ├── hnfreelance.py   the HN contract-work thread
│   ├── remoteyeah.py    RemoteYeah category scraper (JSON-LD + curl_cffi)
│   ├── adzuna.py  usajobs.py  findwork.py     (free key required)
│   ├── ats.py           Greenhouse / Lever / Ashby / Workable
│   ├── ats_extra.py     SmartRecruiters / Recruitee / Personio
│   └── discovery.py     harvests company ATS boards out of what we fetched
├── storage/           SQLite persistence and the duplicate index
│   ├── database.py      connection, schema, migrations
│   └── repository.py    every SQL statement in the project lives here
├── exporters/         outbound adapters
│   ├── html_export.py   the readable report
│   ├── csv_export.py    jobs.csv + worklist.csv
│   └── google_sheets.py append-only sync to the tracking sheet
├── llm/               the optional OpenRouter layer (off without a key)
│   ├── prompts.py       the prompts and their per-task versions
│   ├── enrich.py        batching, caching, retry, fallback, spend cap
│   ├── cv.py            resolving and hashing one CV per track
│   ├── client.py        OpenRouter chat + live pricing
│   └── estimate.py      dry-run cost of a crawl
├── providers/         optional third-party job-data APIs (off by default)
│   ├── theirstack.py    hand-written; the one that matters
│   ├── generic.py       config-driven mapper for the other four
│   ├── budget.py        monthly credit ledger
│   └── runner.py        wrapping, circuit breaker, end-of-run report
├── notifiers/         outbound adapters: Telegram status report
├── status.py          the run summary handed to the notifiers
├── pipeline.py        orchestration — the only module that knows the order
├── config.py          defaults ← .env ← CLI flags
└── cli.py             argument parsing and terminal output

data/jobs.db           the dedupe index (gitignored)
output/                jobs.html, jobs.csv, worklist.csv (gitignored)
scripts/               run_daily.sh, install_timer.sh
systemd/               the 10:00 timer and its service unit
tests/                 217 tests, no network required
legacy/                the original single-file v2 script, kept for reference
```

The flow is one line in [pipeline.py](jobhunt/pipeline.py):

```
fetch → filter → score → dedupe → persist → sheet → notify
```

The sheet is written *before* the notification on purpose, so the Telegram
message reports what actually happened to it rather than what was intended.

### Adding a job board

Write a class with a `fetch()` that returns `Job`s, then add it to `BOARDS`
in [sources/__init__.py](jobhunt/sources/__init__.py). The dict key is the
slug the board is switched on and off by. Nothing else changes.

```python
class MyBoard(Source):
    name = "MyBoard"

    def fetch(self) -> list[Job]:
        payload = self.client.get_json("https://example.com/api/jobs")
        return [make_job(self.name, e["title"], e["company"], e["url"]) for e in payload]
```

A board needing an API key subclasses `KeyedSource` and names its variables:

```python
class MyBoard(KeyedSource):
    name = "MyBoard"
    env_vars = ("MYBOARD_API_KEY",)
```

It is then skipped, not failed, whenever the key is absent — an unconfigured
board is not an outage, and listing it as one teaches you to ignore the
outage list.

### Switching boards on and off

```bash
python3 -m jobhunt sources          # every board, and why any is off
```

```bash
JOBHUNT_SOURCES=themuse,reddit      # allowlist — only these run
JOBHUNT_DISABLE_SOURCES=reddit      # denylist — everything except these
```

### ATS board discovery

Aggregators link straight through to the employer's own board, and job
descriptions quote the apply URL. After each crawl the harvester regexes the
text it already fetched for Greenhouse, Lever, Ashby, Workable, Recruitee and
SmartRecruiters slugs, asks each platform's API whether the board is real,
and adds the ones that answer with actual postings to tomorrow's poll list.
These boards are the highest-signal, least-competitive source there is, and
they cost nothing to find.

```bash
python3 -m jobhunt ats              # what has been found, and what it earned
python3 -m jobhunt ats --all        # include retired boards
```

A board that has produced no scored match 30 days after it was found stops
being polled. **Its row is kept** — that record is what stops the harvester
from rediscovering it the next morning and polling it all over again.

Validation is capped at 25 candidates per run so a busy first crawl doesn't
add minutes to it; the rest are reported as deferred and picked up on the
next run.

### The LLM layer (optional)

Off unless `OPENROUTER_API_KEY` is set. **With no key the crawler scores
exactly as it did before this existed** — the keyword path is the default, not
a fallback.

Two stages, never one:

| Stage | What it does | Cost |
|---|---|---|
| 1 | The keyword filter, loosened for recall when the LLM is on | free |
| 2 | Only stage-1 survivors go to the model | paid |

An unfiltered crawl is ~2,400 postings of which ~95% are irrelevant. Paying a
model to read those would be the entire budget spent on noise, so stage two
never sees them.

Stage one loosens by dropping the **core-keyword-in-title** requirement. That
gate was the only cheap way to stop "Senior HR Lifecycle Specialist" landing
on the AI track, and it cost genuine roles whose titles don't name the
technology. The model replaces it. The title blocklist stays — sending HR
roles to a paid API is exactly the cost this pipeline exists to avoid.

The model does two jobs in one request, because they need the same input and
the description is nearly all of the token cost:

1. **Classify** into one of the four tracks, with a confidence. Below
   `JOBHUNT_LLM_MIN_CONFIDENCE` the verdict is recorded but the keyword track
   is kept. The keyword Rank column stays populated either way, so the two can
   be compared.
2. **Extract** Real location, Remote policy, Salary, Seniority and Visa /
   sponsorship. `Real location` is the valuable one: most postings are headed
   "Remote" and then restrict hiring to one country deep in the body, so the
   model is asked for the constraint stated *anywhere* in the text rather than
   whatever the board put in its location field.

Safety rails, all of them tested:

- **Cached** under fingerprint + model + `PROMPT_VERSION`. A re-run never pays
  twice and never returns a different answer for the same job. Bump
  `PROMPT_VERSION` in [prompts.py](jobhunt/llm/prompts.py) to invalidate.
- **Strict JSON.** A reply that won't parse is retried once, then that batch
  falls back to keyword scoring and is logged. A malformed response never
  drops a job — neither does one that silently omits a posting.
- **Daily spend cap** (`JOBHUNT_LLM_DAILY_CAP_USD`, default $1). On reaching
  it the LLM stops and the run finishes on keywords. The cap is enforced by
  summing a ledger of real costs returned by OpenRouter, so a crash can't lose
  the count. It can be overshot by at most one in-flight batch.

```bash
python3 -m jobhunt llm --estimate --models   # before spending anything
```

### CV fit scoring

A third task, on the same batching, caching and cap. It needs **one CV per
track** in `cv/`, named by slug — `magento.md`, `php.md`, `ai.md`,
`devops.md`, plus an optional `default.md`. Without any, it stays off and the
other two tasks carry on. `JOBHUNT_CV_PATH` overrides the lot with a single
CV used for every track.

A track with no CV of its own is **not** scored against another track's. Those
jobs go unscored and the run reports how many and why — a plausible-looking 74
produced from the wrong document is worse than a blank cell. Batches are
grouped by CV so one request always carries exactly one, which costs a handful
of extra requests and nothing else.

Each stage-one survivor gets a 0-100 **Fit score**, a one-line **Fit verdict**
naming what decided it, and up to four **CV gaps** — things the posting asks
for that the CV does not evidence. The prompt anchors the bands explicitly
(90-100 shortlist, 70-89 strong, 50-69 plausible, 30-49 weak, 0-29 wrong
role), because an unanchored 0-100 scale is exactly what makes a model put
everything between 65 and 75.

**Each CV's hash is part of its fit cache key.** Edit a CV and its scores
recompute; leave it alone and a re-run is free. Two CVs mean two independent
sets of cache rows, so nothing collides. Without that, a re-run would answer
confidently about a document that no longer exists.

Fit then leads the ordering. `priority_score()` uses the fit score when there
is one and falls back to the decayed keyword Rank when there isn't, capped at
100 so the two sit on one comparable scale — rows scored before you had a CV
still sort where they should. Track grouping is unchanged: fit orders jobs
*within* a track, it does not override the Magento-first priority.

```bash
python3 -m jobhunt llm --fit-report          # is it calibrated, or all 70s?
```

### Cover notes

On demand, never automatically:

```bash
python3 -m jobhunt llm --cover-note 5a8f29789a18d4a3   # the Fingerprint column
```

Three sentences — what in the CV matches this role, one concrete number from
the CV, why this company — printed to stdout. Nothing is written to the
sheet. If the CV has no usable number or the posting gives nothing honest to
say about the company, it says so rather than inventing either.

---

## Third-party providers

Optional, off by default, and the most failure-prone part of the crawler.
Configured in [providers.yaml](providers.yaml); **keys are read from the
environment only** — that file gets committed and pasted into tickets, and a
key written into it is refused with a warning rather than used.

| Provider | Free tier | Notes |
|---|---|---|
| **theirstack** | 200 credits/month, 1/job | Technology filter — query Magento directly |
| techmap | 1,000 jobs/month | jobdatafeeds.com |
| jobspipe | free tier | |
| loopcv | | LinkedIn, Indeed and Glassdoor in one call |
| fantasticjobs | usage-based | |

Each block sets `enabled`, `monthly_budget`, `max_credits_per_run`,
`priority`, and a field mapping. **`max_credits_per_run` is the one that
matters**: a daily run against a 200-credit monthly tier spends the month on
the 1st without it, so TheirStack ships at 6/run.

Three things stand between a bad provider and a bad run:

- **The wrapper.** Every call is caught — auth, rate limit, timeout, HTML
  instead of JSON, a renamed field. The provider is marked degraded, the
  reason is logged, and the next one is tried. A run in which all five fail
  still completes on the free scrapers.
- **The circuit breaker.** Three consecutive failures and that provider is
  skipped for the rest of the run.
- **The ledger.** Credits and requests are tracked per provider per calendar
  month in SQLite and checked *before* each call. Exhausted means skipped,
  not called-and-refused — refusal burns the request quota and reads as an
  outage. It warns at 80%.

```bash
python3 -m jobhunt providers              # what is configured and what it has spent
python3 -m jobhunt providers --dry-run    # the exact request, sent nowhere
python3 -m jobhunt run --providers theirstack
python3 -m jobhunt run --free-only
```

Every run ends with a provider table: state (ok / degraded / skipped /
budget-exhausted / circuit-open), jobs returned, credits consumed, budget
remaining.

TheirStack has hand-written code because it is the one that matters. The
other four run on a config-driven mapper: their response shapes are not
verified in this codebase, so endpoint and field names live in
`providers.yaml` where correcting them is a YAML edit rather than a patch.

---

## Duplicate suppression

`data/jobs.db` replaces the old `seen_jobs.json`. Every posting gets a
**fingerprint** — a hash of company plus normalised title, with parentheticals
and trailing clauses stripped, so these collapse to one job:

```
Senior PHP Developer (m/w/d)        ┐
Senior PHP Developer — Remote       ├─→ same fingerprint
Senior PHP Developer, Berlin        ┘
```

The fingerprint is the primary key of the `jobs` table, which makes the
database itself the dedupe mechanism. On every run `JobRepository.partition()`
splits the scraped batch into genuinely new postings and ones already on
record — **only the new ones are exported or sent to Telegram**. Re-seeing a
job just bumps its `times_seen` and `last_seen_at`.

Deduplication happens at two levels:

| Level | What it catches | Where |
|---|---|---|
| Within one run | The same job listed on three boards at once | `scoring.dedupe()` |
| Across runs | The same job still listed tomorrow | `repository.partition()` |

Four tables: `jobs` (the index), `runs` (one row per crawl, so a failed cron
run leaves a trace), `source_stats` (which board died, and when it started),
`ats_boards` (the discovered company boards and what each has earned).

```bash
python3 -m jobhunt stats     # totals by track and source, last 10 runs
```

---

## Commands

```bash
python3 -m jobhunt run                  # crawl, append to sheet, list matches
python3 -m jobhunt run --notify         # ...and send the status report
python3 -m jobhunt run --track magento  # one track only
python3 -m jobhunt run --all            # include already-seen jobs
python3 -m jobhunt run --min-score 15   # strong matches only
python3 -m jobhunt run --per-track 50   # raise the per-track cap
python3 -m jobhunt run --region any     # drop the US region filter
python3 -m jobhunt run --max-age 7      # only jobs posted this week
python3 -m jobhunt run --no-sheet       # skip the sheet sync
python3 -m jobhunt run --no-export      # skip local html/csv files
python3 -m jobhunt run --no-strict-filters  # disable strict language/W2/hybrid/state filters

python3 -m jobhunt sources              # every board, and why any is off
python3 -m jobhunt llm --estimate       # dry-run LLM cost; sends nothing
python3 -m jobhunt llm --models         # ...priced against several models
python3 -m jobhunt llm --compare 20     # keyword track vs LLM track, side by side
python3 -m jobhunt llm --status         # config, cache size, recent spend
python3 -m jobhunt llm --fit-report     # fit distribution + top 10, one crawl
python3 -m jobhunt llm --cover-note ID  # three sentences for one job, to stdout
python3 -m jobhunt providers            # provider config and monthly budgets
python3 -m jobhunt providers --dry-run  # the request each would send; spends nothing
python3 -m jobhunt run --providers theirstack   # only this provider, this run
python3 -m jobhunt run --free-only      # skip every paid provider
python3 -m jobhunt ats                  # ATS boards the harvester found
python3 -m jobhunt ats --all            # ...including retired ones
python3 -m jobhunt sheets --check       # verify Google Sheet access
python3 -m jobhunt stats                # what the database knows
python3 -m jobhunt notify --verify      # check the bot token (getMe)
python3 -m jobhunt notify --test        # send a test message
python3 -m jobhunt notify --send-csv    # manually attach the current CSV
python3 -m jobhunt check-ats lever:acme # verify an ATS board token
python3 -m jobhunt migrate              # import a legacy seen_jobs.json
python3 -m jobhunt reset                # clear the dedupe index
```

Bare `python3 -m jobhunt` with no subcommand behaves like `run`.

---

## Google Sheet setup

The sheet is the deliverable: every day's new jobs are **appended** to it, and
Telegram just reports whether that worked. Your hand-typed STATUS / Date
applied / Notes are never overwritten.

Auth is a **service account** — no browser, no consent screen, no refresh token
that can expire at 3am. That is what lets the 10:00 timer run unattended.

### One-time setup (~5 minutes)

1. **Create a project** at [console.cloud.google.com](https://console.cloud.google.com/projectcreate).
2. **Enable the Sheets API** — APIs & Services → Library → "Google Sheets API"
   → Enable.
3. **Create a service account** — APIs & Services → Credentials →
   Create credentials → Service account. Any name. Skip the optional
   role/access steps.
4. **Download a key** — open the service account → Keys → Add key →
   Create new key → **JSON**. Save it as
   `credentials/service-account.json` in this project.
   (`credentials/` is gitignored.)
5. **Create your spreadsheet**, then copy its id out of the URL:
   `docs.google.com/spreadsheets/d/`**`THIS_LONG_STRING`**`/edit`
6. **Share the sheet with the service account.** Open the JSON key, find
   `client_email` (it looks like
   `jobhunt@my-project.iam.gserviceaccount.com`), and share the spreadsheet
   with that address as **Editor**.

   *This step is the one everyone forgets. Without it every call returns 403 —
   a service account is a separate identity, not you.*

7. **Fill in `.env`:**

```ini
GOOGLE_CREDENTIALS_FILE=credentials/service-account.json
GOOGLE_SPREADSHEET_ID=1AbC...xYz
GOOGLE_SHEET_NAME=Jobs
```

8. **Verify:**

```bash
python3 -m jobhunt sheets --check
```

This prints the service account email, confirms access, and creates the tab
and header row if they don't exist yet.

### Sheet columns

26 columns, in this order:

| Written by the crawl | Reserved for enrichment | Yours to fill in |
|---|---|---|
| Date added, Posted date, Date accuracy, Age at add, Priority, Track, Rank, Role, Company, Source, Provider, Link, Fingerprint | Fit score, Fit verdict, CV gaps, Real location, Remote policy, Salary, Seniority, Visa / sponsorship | **STATUS**, Date applied, Applied via, Follow-up sent, Notes |

The enrichment columns are written blank for now — they exist so that the
stages that fill them can do so without moving anything. `Provider` reads
`free-scraper` for everything the crawler finds today; it is there to tell
these apart from a paid feed later.

`Priority` reads `APPLY TODAY` for any Magento role or anything ranked ≥85.
`Fingerprint` is the dedupe key — keep it if you ever want to re-sync, or just
hide the column.

The header is reconciled by name on every run. A sheet written by an older
version is remapped onto the current columns, which keeps hand-edited values
where they belong; the tab is snapshotted to
`output/sheet_backup_premigration_<timestamp>.csv` before anything is
rewritten, and if that snapshot can't be written the migration doesn't run.

Because deduplication is driven by the database rather than the sheet,
**deleting a row will not bring that job back** on the next run. To force a
job to reappear, clear its fingerprint from the database (`jobhunt reset`
clears everything).

---

## Telegram

Telegram receives a **status report**, not a file — the detail lives in the
sheet.

1. Message [@BotFather](https://t.me/BotFather), send `/newbot`, copy the token.
2. **Open a chat with your bot and press Start.** A bot cannot message you
   until you have messaged it — until then the API returns `chat not found`
   even with a valid token.
3. Get your chat id from
   `https://api.telegram.org/bot<TOKEN>/getUpdates`. Group ids are negative.
4. Put both in `.env`:

```ini
TELEGRAM_BOT_TOKEN=123456789:AAF...
TELEGRAM_CHAT_IDS=12345678,-100987654321
```

5. Verify, then test:

```bash
python3 -m jobhunt notify --verify
python3 -m jobhunt notify --test
```

### What the daily message looks like

```
🟢 jobhunt — 2 new jobs

📄 Sheet: updated — 2 rows appended
Open the sheet →

Magento 2 1 · DevOps 1

• PHP Magento Backend Developer
   TDot Digital · 72 · 7d
• Senior DevOps (AWS)
   Acme · 116 · 2d

Scanned 1878 postings · 575 matched · 573 already known
```

A message arrives **every day**, including quiet ones (`⚪️ no new jobs today`)
— silence should mean the timer is broken, not that there was nothing to say.
A sheet failure comes through as `🔴` with the API error inline, and dead
sources are appended as `⚠️ Sources down: …`.

Chats are delivered to independently, so one bad id never blocks the others.
With nothing configured the run still completes and exports locally — it just
reports the send as skipped.

To send a CSV by hand anyway:

```bash
python3 -m jobhunt notify --send-csv
```

---

## The daily 10:00 run

A **systemd user timer**, installed by:

```bash
./scripts/install_timer.sh              # install and enable
./scripts/install_timer.sh --uninstall  # remove
```

`Persistent=true` means a run missed while the machine was off fires on the
next boot rather than being skipped.

```bash
systemctl --user list-timers jobhunt.timer   # when it next runs
systemctl --user start jobhunt.service       # run it right now
journalctl --user -u jobhunt -f              # follow the logs
journalctl --user -u jobhunt -n 50           # last run's output
```

**One caveat:** user timers only fire while you have an active login session.
To let it run headless:

```bash
sudo loginctl enable-linger $USER
```

<details>
<summary>crontab equivalent, for other machines</summary>

```cron
0 10 * * * cd /home/behzad/Projects/jobCrawler && ./scripts/run_daily.sh >> logs/cron.log 2>&1
```

Note that cron silently skips a run if the machine is off at 10:00, which the
systemd timer does not.
</details>

---

## Tuning what counts as a match

Everything is in [jobhunt/domain/tracks.py](jobhunt/domain/tracks.py) — pure
data, no I/O.

- `TRACKS[name]["priority"]` — multiplies the score. Magento's `3.0` is what
  makes it win ties by design.
- `TRACKS[name]["core"]` — at least one must appear or the track doesn't apply
  at all. This gate is why "product catalog" alone no longer lands a job in the
  Magento track.
- `TRACKS[name]["keywords"]` — weights. A hit in the **title** counts double.
- `UNIVERSAL_BONUS` — applied to every track (remote, seniority, US signals).
- `EXCLUDE` / `NEGATIVE_TITLE` — instant disqualifiers. A non-engineering title
  is rejected outright, because penalising after the priority multiplier was
  too weak to stop an "Office Assistant" at an e-commerce agency scoring 39 on
  the ×3.0 Magento track.

Ranking is match quality **decayed by age** — a perfect match from five weeks
ago ranks below a good match from this morning. Compare scores only *within* a
track; the priority multiplier makes cross-track numbers meaningless.

Add ATS boards (highest signal, lowest competition) to `.env` after verifying
the token:

```bash
python3 -m jobhunt check-ats greenhouse:someshop
```

### RemoteYeah & strict filters

`jobhunt/sources/remoteyeah.py` scrapes `remoteyeah.com/remote-<role>-jobs`
using `curl_cffi` (`chrome120` TLS impersonation), extracts schema.org
`JobPosting` JSON-LD (exact `datePosted`, `applicantLocationRequirements`,
`jobLocationType`, `employmentType`, `skills`, and `description`) with HTML
fallbacks, and stops pagination once it hits a URL already stored in SQLite.

Configure via `.env`:
- `JOBHUNT_REMOTEYEAH_ROLES` (default: `PHP,Laravel,DevOps Engineer,Machine Learning`)
- `JOBHUNT_REMOTEYEAH_MAX_PAGES` (default: `3`, `0` = unlimited)
- `JOBHUNT_REMOTEYEAH_DELAY` (default: `1.0` seconds between requests)
- `JOBHUNT_STRICT_FILTERS` (default: `1`; disable per-run with `--no-strict-filters`)

When strict filters are enabled (`jobhunt/domain/filters.py`), postings are also
checked against conservative rules ported from RemoteYeah:
- **Location & work-mode**: excludes non-`TELECOMMUTE` `jobLocationType`, hybrid/on-site descriptions (unless "or fully remote" / "remote/hybrid" is offered), non-US title regions, and (when `JOBHUNT_REGION=us`) non-US locations or US state restrictions excluding Illinois.
- **Language**: excludes postings requiring non-English fluency or written primarily in French, Spanish, German, or Portuguese (while allowing "nice to have" / "a plus").
- **Employment type**: excludes explicit W2-only, direct-hire, or permanent-employee roles while allowing contract, 1099/C2C, and general full-time roles.

---

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

21 tests over the domain rules and the storage layer. No network access
needed — the dedupe guarantees are covered directly.
