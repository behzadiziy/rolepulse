#!/usr/bin/env bash
# Production installer for RHEL-family servers
# (CentOS Stream 9/10, Rocky 9/10, AlmaLinux 9/10).
#
# Idempotent — safe to re-run after a code update.
#
#   sudo ./scripts/deploy_centos.sh
#
# Environment overrides:
#   INSTALL_DIR=/opt/rolepulse   where the app lives
#   RUN_USER=rolepulse           the service account it runs as
#   PYTHON=python3.12            interpreter to build the venv with

set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/rolepulse}"
RUN_USER="${RUN_USER:-rolepulse}"
PYTHON="${PYTHON:-}"

log()  { printf '\n\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[fail]\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "Run with sudo."

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# ── 1. Pick an interpreter ───────────────────────────────────────────────────
# rolepulse needs >= 3.10. RHEL 9's default python3 is 3.9, so prefer an
# explicitly installed newer one.
if [[ -z "$PYTHON" ]]; then
  for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" &>/dev/null; then
      version=$("$candidate" -c 'import sys; print("%d%02d" % sys.version_info[:2])')
      if [[ "$version" -ge 310 ]]; then PYTHON="$candidate"; break; fi
    fi
  done
fi
[[ -n "$PYTHON" ]] || die "No Python >= 3.10 found. Run: dnf install -y python3.12"

log "Using $($PYTHON --version) at $(command -v "$PYTHON")"

sqlite_ok=$("$PYTHON" - <<'PY'
import sqlite3
v = tuple(int(p) for p in sqlite3.sqlite_version.split(".")[:2])
print("yes" if v >= (3, 24) else sqlite3.sqlite_version)
PY
)
[[ "$sqlite_ok" == "yes" ]] || die "SQLite $sqlite_ok is too old (need >= 3.24). Use RHEL/Rocky/Alma 9+."

# ── 2. Service account ───────────────────────────────────────────────────────
if ! id "$RUN_USER" &>/dev/null; then
  log "Creating system user '$RUN_USER'"
  useradd --system --home-dir "$INSTALL_DIR" --shell /sbin/nologin "$RUN_USER"
else
  log "User '$RUN_USER' already exists"
fi

# ── 3. Copy the application ──────────────────────────────────────────────────
log "Installing to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
if [[ "$SOURCE_DIR" != "$INSTALL_DIR" ]]; then
  # Never clobber live secrets, the database, or the venv on a redeploy.
  rsync -a --delete \
    --exclude '.venv/' --exclude 'data/' --exclude 'output/' \
    --exclude 'logs/' --exclude '.env' --exclude 'credentials/' \
    --exclude '__pycache__/' --exclude '.pytest_cache/' --exclude '.git/' \
    "$SOURCE_DIR/" "$INSTALL_DIR/"
fi
mkdir -p "$INSTALL_DIR"/{data,output,logs,credentials}

# ── 4. Virtualenv ────────────────────────────────────────────────────────────
log "Building virtualenv"
if [[ ! -x "$INSTALL_DIR/.venv/bin/python" ]]; then
  "$PYTHON" -m venv "$INSTALL_DIR/.venv"
fi
"$INSTALL_DIR/.venv/bin/pip" install --quiet --upgrade pip

# Editable install rather than a bare `pip install -r requirements.txt`.
# It pins the package to $INSTALL_DIR and provides the `rolepulse` console
# script, which — unlike `python -m rolepulse` — never picks up a stray
# rolepulse/ directory from the caller's cwd.
"$INSTALL_DIR/.venv/bin/pip" install --quiet -e "$INSTALL_DIR"

ROLEPULSE_BIN="$INSTALL_DIR/.venv/bin/rolepulse"
[[ -x "$ROLEPULSE_BIN" ]] || die "Editable install did not produce $ROLEPULSE_BIN"

# ── 5. Ownership and permissions ─────────────────────────────────────────────
log "Setting ownership and permissions"
chown -R "$RUN_USER:$RUN_USER" "$INSTALL_DIR"
chmod 750 "$INSTALL_DIR"
chmod 700 "$INSTALL_DIR/credentials"
[[ -f "$INSTALL_DIR/.env" ]] && chmod 600 "$INSTALL_DIR/.env"
find "$INSTALL_DIR/credentials" -type f -exec chmod 600 {} \; 2>/dev/null || true
chmod +x "$INSTALL_DIR/scripts/"*.sh 2>/dev/null || true

# ── 6. systemd units ─────────────────────────────────────────────────────────
log "Installing systemd units"
for unit in rolepulse.service rolepulse.timer; do
  sed -e "s|@INSTALL_DIR@|$INSTALL_DIR|g" -e "s|@RUN_USER@|$RUN_USER|g" \
    "$INSTALL_DIR/systemd/system/$unit" > "/etc/systemd/system/$unit"
done
systemctl daemon-reload

# ── 7. SELinux ───────────────────────────────────────────────────────────────
if command -v getenforce &>/dev/null && [[ "$(getenforce)" != "Disabled" ]]; then
  log "SELinux is $(getenforce) — relabelling $INSTALL_DIR"
  restorecon -R "$INSTALL_DIR" 2>/dev/null || warn "restorecon failed (usually harmless)"
fi

# ── 8. Report ────────────────────────────────────────────────────────────────
log "Environment check"
# Run from $INSTALL_DIR via the console script so paths resolve against the
# install, not against whatever directory the deploy was launched from.
(cd "$INSTALL_DIR" && sudo -u "$RUN_USER" "$ROLEPULSE_BIN" doctor) || true

cat <<EOF

────────────────────────────────────────────────────────────────
Installed to $INSTALL_DIR, running as '$RUN_USER'.

Timezone is $(timedatectl show -p Timezone --value 2>/dev/null || echo unknown).
The timer fires at 10:00 in THAT zone.
  sudo timedatectl set-timezone Asia/Tehran     # if it needs changing

Next:
  1. Put secrets in place (if this is a fresh install):
       sudo -u $RUN_USER vi $INSTALL_DIR/.env
       sudo install -o $RUN_USER -g $RUN_USER -m600 \\
            service-account.json $INSTALL_DIR/credentials/service-account.json
  2. Re-check:   sudo -u $RUN_USER $ROLEPULSE_BIN doctor
  3. Test once:  sudo systemctl start rolepulse.service
                 sudo journalctl -u rolepulse -n 40 --no-pager
  4. Enable:     sudo systemctl enable --now rolepulse.timer
                 systemctl list-timers rolepulse.timer

Always invoke it as $ROLEPULSE_BIN — 'python -m rolepulse' resolves against the
current directory and will use the wrong copy if you run it from a checkout.
────────────────────────────────────────────────────────────────
EOF
