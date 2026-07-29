# jobhunt

Multi-track job aggregator. Watches ~10 job sources, scores every posting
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
│   ├── remoteok.py  remotive.py  arbeitnow.py  jobicy.py  himalayas.py
│   ├── weworkremotely.py  djinni.py  hackernews.py
│   └── ats.py           Greenhouse / Lever / Ashby / Workable
├── storage/           SQLite persistence and the duplicate index
│   ├── database.py      connection, schema, migrations
│   └── repository.py    every SQL statement in the project lives here
├── exporters/         outbound adapters
│   ├── html_export.py   the readable report
│   ├── csv_export.py    jobs.csv + worklist.csv
│   └── google_sheets.py append-only sync to the tracking sheet
├── notifiers/         outbound adapters: Telegram status report
├── status.py          the run summary handed to the notifiers
├── pipeline.py        orchestration — the only module that knows the order
├── config.py          defaults ← .env ← CLI flags
└── cli.py             argument parsing and terminal output

data/jobs.db           the dedupe index (gitignored)
output/                jobs.html, jobs.csv, worklist.csv (gitignored)
scripts/               run_daily.sh, install_timer.sh
systemd/               the 10:00 timer and its service unit
tests/                 21 tests, no network required
legacy/                the original single-file v2 script, kept for reference
```

The flow is one line in [pipeline.py](jobhunt/pipeline.py):

```
fetch → filter → score → dedupe → persist → sheet → notify
```

The sheet is written *before* the notification on purpose, so the Telegram
message reports what actually happened to it rather than what was intended.

### Adding a job board

Write a class with a `fetch()` that returns `Job`s, then add it to
`PUBLIC_BOARDS` in [sources/__init__.py](jobhunt/sources/__init__.py).
Nothing else changes.

```python
class MyBoard(Source):
    name = "MyBoard"

    def fetch(self) -> list[Job]:
        payload = self.client.get_json("https://example.com/api/jobs")
        return [make_job(self.name, e["title"], e["company"], e["url"]) for e in payload]
```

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

Three tables: `jobs` (the index), `runs` (one row per crawl, so a failed cron
run leaves a trace), `source_stats` (which board died, and when it started).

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

| Written by jobhunt | Yours to fill in |
|---|---|
| Date added, Priority, Track, Rank, Age, Role, Company, Source, Link, Fingerprint | **STATUS**, Date applied, Applied via, Follow-up sent, Notes |

`Priority` reads `APPLY TODAY` for any Magento role or anything ranked ≥85.
`Fingerprint` is the dedupe key — keep it if you ever want to re-sync, or just
hide the column.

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

---

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

21 tests over the domain rules and the storage layer. No network access
needed — the dedupe guarantees are covered directly.
