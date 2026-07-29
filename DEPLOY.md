# Deploying jobhunt to a CentOS server

Target: **CentOS Stream 9/10, Rocky Linux 9/10, or AlmaLinux 9/10.**

The app runs as a dedicated unprivileged system user under a systemd timer.
It makes **outbound HTTPS only** — no inbound ports, no web server, no reverse
proxy, nothing to expose.

---

## Read this before you start

Two things about enterprise Linux will break a naive install. Both are handled
by the deploy script, but you should know why.

**1. The default `python3` is too old.** jobhunt needs **Python ≥ 3.10**; RHEL 9
ships 3.9 as `python3`. Install a newer one from AppStream — it coexists
happily with the system Python, which other OS tooling depends on. Never
replace `/usr/bin/python3`.

**2. CentOS 7 will not work at all.** It ships SQLite 3.7, and jobhunt's
deduplication needs upsert support (SQLite ≥ 3.24). CentOS 7 is also EOL as of
June 2024. Use a 9 or 10 release.

RHEL 9 ships SQLite 3.34.1, which is fine — jobhunt deliberately avoids the
`RETURNING` clause (SQLite ≥ 3.35) for exactly this reason.

You can confirm any box in one line before committing to it:

```bash
python3 -c "import sys,sqlite3; print(sys.version.split()[0], sqlite3.sqlite_version)"
```

---

## 1. Prepare the server

```bash
sudo dnf -y update
sudo dnf -y install python3.12 python3.12-pip git rsync
```

If `python3.12` isn't found, `python3.11` works too. On CentOS Stream 10 the
default `python3` is already 3.12, so this is a no-op.

### Set the timezone — do not skip this

The timer fires at 10:00 in the **server's** timezone. A cloud VM is almost
always on UTC, which is very unlikely to be what you want.

```bash
timedatectl                                  # what is it now?
sudo timedatectl set-timezone Asia/Tehran    # your zone
```

### Confirm outbound HTTPS works

```bash
curl -sI https://remotive.com | head -1
curl -sI https://api.telegram.org | head -1
curl -sI https://sheets.googleapis.com | head -1
```

All three must answer. If they don't, you have an egress firewall or proxy to
sort out first — nothing else will work.

---

## 2. Get the code onto the server

Whichever you prefer:

```bash
# From your laptop
rsync -av --exclude '.venv' --exclude 'data' --exclude 'output' \
          --exclude 'logs' --exclude '__pycache__' \
      ~/Projects/jobCrawler/ user@server:/tmp/jobhunt-src/
```

```bash
# Or from git
git clone <your-repo-url> /tmp/jobhunt-src
```

**Do not rsync `.env` or `credentials/`** into a shared location. Those go on
in step 4, with the right ownership.

---

## 3. Run the installer

```bash
cd /tmp/jobhunt-src
sudo ./scripts/deploy_centos.sh
```

It is idempotent — safe to re-run on every deploy. It will:

1. Find a Python ≥ 3.10 and verify SQLite ≥ 3.24
2. Create the `jobhunt` system user (`/sbin/nologin`, no password)
3. Sync the code to `/opt/jobhunt`, **preserving** `.env`, `credentials/`,
   `data/`, `output/` and `logs/` if they already exist
4. Build the virtualenv and install dependencies
5. Lock down permissions (`750` on the app, `700` on `credentials/`, `600` on secrets)
6. Install and template the systemd units
7. Run `restorecon` if SELinux is enabled
8. Print a `jobhunt doctor` report

Override the defaults if you want a different layout:

```bash
sudo INSTALL_DIR=/srv/jobhunt RUN_USER=crawler ./scripts/deploy_centos.sh
```

---

## 4. Install the secrets

Two files the installer deliberately never copies for you.

### `.env`

```bash
sudo -u jobhunt cp /opt/jobhunt/.env.example /opt/jobhunt/.env
sudo -u jobhunt vi /opt/jobhunt/.env
```

Fill in:

```ini
TELEGRAM_BOT_TOKEN=<from @BotFather>
TELEGRAM_CHAT_IDS=<comma-separated chat ids>

GOOGLE_CREDENTIALS_FILE=credentials/service-account.json
GOOGLE_SPREADSHEET_ID=<the long id in the sheet URL>
GOOGLE_SHEET_NAME=jobs
```

Copy the real values from your working `.env` — never commit them.

### The service-account key

Copy it up out of band (scp), then install it with the right owner and mode in
one step:

```bash
sudo install -o jobhunt -g jobhunt -m 600 \
     /tmp/service-account.json /opt/jobhunt/credentials/service-account.json
sudo rm -f /tmp/service-account.json      # don't leave it in /tmp
```

```bash
sudo chmod 600 /opt/jobhunt/.env
sudo chown jobhunt:jobhunt /opt/jobhunt/.env
```

### Bring the history across (optional but recommended)

Without this the server has an empty database and will treat all ~570
currently-listed jobs as new on its first run — one enormous sheet append and
one enormous Telegram message.

```bash
# From your laptop
scp ~/Projects/jobCrawler/data/jobs.db user@server:/tmp/
```

```bash
sudo install -o jobhunt -g jobhunt -m 644 /tmp/jobs.db /opt/jobhunt/data/jobs.db
```

---

## 5. Verify before enabling anything

```bash
sudo -u jobhunt /opt/jobhunt/.venv/bin/python -m jobhunt doctor
```

You want **All checks passed** — environment, paths, Telegram token, Google
Sheet access, and database, in one report. Fix anything it flags before
continuing.

Then a real run, by hand:

```bash
sudo systemctl start jobhunt.service
sudo journalctl -u jobhunt -n 50 --no-pager
```

You should see all 10 sources fetch, the sheet result, and a Telegram message
arrive on your phone.

---

## 6. Enable the timer

```bash
sudo systemctl enable --now jobhunt.timer
systemctl list-timers jobhunt.timer
```

```
NEXT                        LEFT     LAST  PASSED  UNIT           ACTIVATES
Thu 2026-07-30 10:00:00 +0330  21h    -     -       jobhunt.timer  jobhunt.service
```

Check that `NEXT` reads 10:00 in **your** timezone. If it shows UTC, go back
and set the timezone, then `sudo systemctl restart jobhunt.timer`.

---

## Day-to-day operations

```bash
# Health
sudo -u jobhunt /opt/jobhunt/.venv/bin/python -m jobhunt doctor
sudo -u jobhunt /opt/jobhunt/.venv/bin/python -m jobhunt stats

# Logs
sudo journalctl -u jobhunt -f                    # follow
sudo journalctl -u jobhunt --since today
sudo journalctl -u jobhunt -p err --since "1 week ago"

# Timer
systemctl list-timers jobhunt.timer
sudo systemctl start jobhunt.service             # run right now
sudo systemctl disable --now jobhunt.timer       # pause the schedule

# Deploy an update
cd /tmp/jobhunt-src && git pull
sudo ./scripts/deploy_centos.sh                  # preserves secrets + database
```

Logs go to journald, which rotates on its own — no logrotate config needed.
Cap the journal if disk is tight:

```bash
sudo journalctl --vacuum-time=90d
```

---

## Hardening notes

The unit runs with `ProtectSystem=strict`, `ProtectHome=true`,
`NoNewPrivileges`, `PrivateTmp`, a syscall filter, and network families
restricted to IPv4/IPv6/Unix. The only writable paths are `data/`, `output/`
and `logs/`.

If you move the install, the `ReadWritePaths` line must move with it — the
deploy script templates this for you, so re-run it rather than hand-editing
`/etc/systemd/system/jobhunt.service`.

Verify the sandbox after any change:

```bash
systemd-analyze security jobhunt.service
```

### Backups

Everything that matters is two files plus the sheet (which Google already
keeps versioned):

```bash
sudo tar czf /root/jobhunt-backup-$(date +%F).tar.gz \
     -C /opt/jobhunt data .env credentials
```

`data/jobs.db` is the dedupe index. Lose it and the next run re-reports every
currently-listed job as new.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Python 3.10+ required` on start | venv built with system 3.9 | `sudo dnf install -y python3.12`, delete `/opt/jobhunt/.venv`, re-run the deploy script |
| `no such table: jobs` | database file unwritable | `sudo chown -R jobhunt:jobhunt /opt/jobhunt/data` |
| `Read-only file system` in the log | writing outside `ReadWritePaths` | re-run the deploy script so the unit is re-templated |
| Sheet returns 403 | sheet not shared with the service account | share it with the `client_email` from the JSON key, as **Editor** |
| Telegram `chat not found` | nobody has messaged the bot | open the bot in Telegram, press **Start** |
| Timer never fires | wrong timezone, or timer not enabled | `timedatectl`; `systemctl list-timers jobhunt.timer` |
| Runs but no message | Telegram not configured | `jobhunt doctor` |
| SELinux denials | mislabelled files | `sudo restorecon -Rv /opt/jobhunt`; inspect with `sudo ausearch -m avc -ts recent` |

Whatever the symptom, start here:

```bash
sudo -u jobhunt /opt/jobhunt/.venv/bin/python -m jobhunt doctor
sudo journalctl -u jobhunt -n 100 --no-pager
```
