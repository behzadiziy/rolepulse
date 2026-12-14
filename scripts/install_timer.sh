#!/usr/bin/env bash
# Install (or refresh) the systemd user timer that runs rolepulse at 10:00 daily.
#
#   ./scripts/install_timer.sh            install and enable
#   ./scripts/install_timer.sh --uninstall  remove it again

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="$HOME/.config/systemd/user"

if [[ "${1:-}" == "--uninstall" ]]; then
  systemctl --user disable --now rolepulse.timer 2>/dev/null || true
  rm -f "$UNIT_DIR/rolepulse.service" "$UNIT_DIR/rolepulse.timer"
  systemctl --user daemon-reload
  echo "Removed rolepulse.timer and rolepulse.service."
  exit 0
fi

mkdir -p "$UNIT_DIR"

# Units are templated so the project can live anywhere.
sed "s|@PROJECT_DIR@|$PROJECT_DIR|g" "$PROJECT_DIR/systemd/rolepulse.service" \
  > "$UNIT_DIR/rolepulse.service"
cp "$PROJECT_DIR/systemd/rolepulse.timer" "$UNIT_DIR/rolepulse.timer"

chmod +x "$PROJECT_DIR/scripts/run_daily.sh"

systemctl --user daemon-reload
systemctl --user enable --now rolepulse.timer

# Without lingering, user timers only run while a session is open — a headless
# 10:00 firing would be silently skipped after a logout.
if ! loginctl show-user "$USER" --property=Linger 2>/dev/null | grep -q "Linger=yes"; then
  echo
  echo "NOTE: lingering is off, so this timer only fires while you are logged in."
  echo "      To let it run regardless:  sudo loginctl enable-linger $USER"
fi

echo
systemctl --user list-timers rolepulse.timer --no-pager
