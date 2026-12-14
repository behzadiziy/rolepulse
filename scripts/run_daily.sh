#!/usr/bin/env bash
# Entrypoint for the systemd timer. Runs a full crawl and pushes to Telegram.
#
# Any extra arguments are forwarded to `rolepulse run`, so the unit can be
# tweaked without editing this script:
#   ExecStart=.../run_daily.sh --track php --min-score 20

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

mkdir -p logs

# Prefer a project virtualenv when one exists, otherwise fall back to system python.
if [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  PYTHON="$PROJECT_DIR/.venv/bin/python"
else
  PYTHON="${PYTHON:-$(command -v python3)}"
fi

echo "=== rolepulse run $(date -Is) ==="
exec "$PYTHON" -m rolepulse run --notify "$@"
