#!/usr/bin/env bash
# Run the bot 24/7 on a Linux server (Ubuntu or Debian) with Docker, deployed from this Mac over SSH.
#
#   scripts/deploy_server.sh user@server-ip           first deploy, and every update after a code change
#   scripts/deploy_server.sh user@server-ip status    container state and health check
#   scripts/deploy_server.sh user@server-ip logs      follow the bot's logs (Ctrl+C stops following only)
#   scripts/deploy_server.sh user@server-ip stop      stop the bot on the server
#
# Needs: `ssh user@server-ip` working with your SSH key, and a filled-in .env in this folder.
# Deploys the last git commit (not uncommitted edits). Stops the bot on this Mac, because only one
# copy can talk to Telegram.
set -euo pipefail

TARGET="${1:-}"
ACTION="${2:-deploy}"
[ -n "$TARGET" ] || { sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="job-search-ai"  # in the server user's home folder
SSH_OPTS=(-o ConnectTimeout=15 -o ServerAliveInterval=30)

remote() { ssh "${SSH_OPTS[@]}" "$TARGET" "$@"; }

if [ "$(remote 'id -u')" = "0" ]; then SUDO=""; else SUDO="sudo"; fi
DC="$SUDO docker compose"

health() { remote "curl -s --max-time 5 http://127.0.0.1:8765/health || echo 'no answer'"; }

case "$ACTION" in
  status)
    remote "cd $DIR && $DC ps"
    echo "health: $(health)"
    ;;
  logs)
    ssh -t "${SSH_OPTS[@]}" "$TARGET" "cd $DIR && $DC logs -f --tail 50 bot"
    ;;
  stop)
    remote "cd $DIR && $DC down"
    echo "Stopped on the server. To run it on this Mac again: scripts/mac_service.sh install"
    ;;
  deploy)
    [ -f "$ROOT/.env" ] || { echo "No .env in $ROOT. Fill it in first." >&2; exit 1; }
    git -C "$ROOT" diff --quiet HEAD -- 2>/dev/null \
      || echo "Note: uncommitted changes are NOT deployed, only the last commit. Commit them first if you need them."

    echo "1/6 Connecting to $TARGET ($(remote 'uname -sm'))"

    echo "2/6 Installing Docker on the server (first time only)"
    remote "command -v docker >/dev/null 2>&1 || (curl -fsSL https://get.docker.com | $SUDO sh)" >/dev/null
    # 1 GB machines (free-tier VMs) need swap space to build the image. /proc/swaps has only its
    # header line when no swap is on (swapon itself isn't on a normal user's PATH on Debian).
    remote "set -e
      if [ \"\$(awk '/MemTotal/ {print int(\$2/1024)}' /proc/meminfo)\" -lt 2000 ] && [ \"\$(wc -l < /proc/swaps)\" -le 1 ]; then
        if [ ! -e /swapfile ]; then
          $SUDO fallocate -l 2G /swapfile && $SUDO chmod 600 /swapfile && $SUDO mkswap /swapfile >/dev/null
        fi
        $SUDO swapon /swapfile
        grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | $SUDO tee -a /etc/fstab >/dev/null
        echo '   swap on: 2 GB'
      fi"

    echo "3/6 Copying the code (last commit) and .env"
    # Replace the old code (so files deleted here are deleted there too); the server's .env is overwritten next.
    git -C "$ROOT" archive --format=tar HEAD \
      | remote "mkdir -p $DIR && find $DIR -mindepth 1 -maxdepth 1 ! -name .env -exec rm -rf {} + && tar -x -C $DIR"
    remote "umask 077 && cat > $DIR/.env" <"$ROOT/.env"  # readable only by the server user

    echo "4/6 Building the bot on the server (the first build takes a few minutes)"
    remote "cd $DIR && $DC build --quiet"

    echo "5/6 Stopping the bot on this Mac"
    "$ROOT/scripts/mac_service.sh" uninstall >/dev/null 2>&1 || true

    echo "6/6 Starting the bot on the server"
    remote "cd $DIR && $DC up -d --remove-orphans" >/dev/null
    state=""
    for _ in $(seq 1 40); do
      state=$(remote "$SUDO docker inspect -f '{{.State.Health.Status}}' job-search-ai 2>/dev/null || true")
      [ "$state" = "healthy" ] || [ "$state" = "unhealthy" ] && break
      sleep 5
    done
    if [ "$state" = "healthy" ]; then
      echo "Done: the bot runs on the server 24/7 and restarts by itself after a crash or a server reboot."
      echo "health: $(health)"
    else
      echo "The bot did not report healthy (state: ${state:-unknown}). Recent logs:" >&2
      remote "cd $DIR && $DC logs --tail 30 bot" >&2 || true
      echo "To run it on this Mac again meanwhile: scripts/mac_service.sh install" >&2
      exit 1
    fi
    ;;
  *)
    echo "Unknown action '$ACTION'. Use: status, logs or stop (or nothing to deploy)." >&2
    exit 1
    ;;
esac
