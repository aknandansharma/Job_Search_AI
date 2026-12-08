#!/usr/bin/env bash
# Run the bot in the background on macOS with launchd: it starts at login and restarts after a crash.
#
#   scripts/mac_service.sh install     install (or reinstall) and start it
#   scripts/mac_service.sh restart     restart it, e.g. after changing .env or the code
#   scripts/mac_service.sh status      is it running? (and the health check)
#   scripts/mac_service.sh logs        follow logs/app.log (Ctrl+C stops following, not the bot)
#   scripts/mac_service.sh uninstall   stop it (and any copy started by hand here) and remove it from login
#
# The bot only runs while the Mac is awake. For 24/7, run it on a server (README, "Running it 24/7").
set -euo pipefail

LABEL="com.jobsearchai.bot"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
PYTHON="$ROOT/.venv/bin/python"

xml() { sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' <<<"$1"; }

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

# PIDs of bot copies started from THIS folder (a "python -m app.main" of another project is left alone).
our_bots() {
  local pid cwd
  for pid in $(pgrep -f -- "-m app\.main" 2>/dev/null || true); do
    cwd=$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')
    [ "$cwd" = "$ROOT" ] && echo "$pid"
  done
  return 0
}

write_plist() {
  local root python
  root="$(xml "$ROOT")"
  python="$(xml "$PYTHON")"
  cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$python</string>
    <string>-u</string>
    <string>-m</string>
    <string>app.main</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$root</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>LOG_CONSOLE</key>
    <string>false</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <!-- Restart after a crash or a failed start (e.g. no network yet), but not after a clean stop. -->
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>ThrottleInterval</key>
  <integer>30</integer>
  <!-- Only errors from before logging starts (e.g. a bad .env) land here; everything else is in logs/app.log. -->
  <key>StandardOutPath</key>
  <string>$root/logs/service.log</string>
  <key>StandardErrorPath</key>
  <string>$root/logs/service.log</string>
</dict>
</plist>
EOF
}

case "${1:-}" in
  install)
    [ -x "$PYTHON" ] || { echo "No virtualenv at $PYTHON. Follow the Setup steps in README.md first." >&2; exit 1; }
    [ -f "$ROOT/.env" ] || { echo "No .env file. Copy .env.example to .env and fill it in first." >&2; exit 1; }
    loaded && launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    # Only one copy can talk to Telegram: stop one started by hand (e.g. in a terminal) before the service starts.
    for pid in $(our_bots); do
      echo "Stopping the copy of the bot already running (pid $pid)..."
      kill -INT "$pid" 2>/dev/null || true
      for _ in $(seq 1 30); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    done
    if [ -n "$(our_bots)" ]; then
      echo "A copy of the bot is still running. Stop it (Ctrl+C in its terminal) and run install again." >&2
      exit 1
    fi
    mkdir -p "$ROOT/logs" "$HOME/Library/LaunchAgents"
    write_plist
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "Installed. The bot is starting now and will start again at every login."
    echo "Check it with: scripts/mac_service.sh status"
    ;;
  restart)
    loaded || { echo "Not installed. Run: scripts/mac_service.sh install" >&2; exit 1; }
    launchctl kickstart -k "$DOMAIN/$LABEL"
    echo "Restarted."
    ;;
  status)
    if loaded; then
      launchctl print "$DOMAIN/$LABEL" | grep -E "^[[:space:]]+(state|pid|last exit code) =" | sed 's/^[[:space:]]*//'
      port=$(grep -E '^HEALTH_PORT=' "$ROOT/.env" 2>/dev/null | cut -d= -f2 || true)
      echo "health: $(curl -s --max-time 5 "http://127.0.0.1:${port:-8765}/health" || echo 'no answer')"
    else
      echo "Not installed."
    fi
    ;;
  logs)
    tail -n 30 -f "$ROOT/logs/app.log"
    ;;
  uninstall)
    loaded && launchctl bootout "$DOMAIN/$LABEL" || true
    rm -f "$PLIST"
    # Also stop a copy started by hand from this folder (e.g. before the bot moves to a server).
    for pid in $(our_bots); do
      kill -INT "$pid" 2>/dev/null || true
      for _ in $(seq 1 30); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    done
    echo "Stopped and removed. The bot no longer starts at login."
    ;;
  *)
    sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
    ;;
esac
