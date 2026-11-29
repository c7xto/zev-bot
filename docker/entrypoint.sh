#!/usr/bin/env bash
# Container entry point (runs as the non-root user "zevbot", under tini). Commands:
#   run           (default) start the bridge, wait until it is connected, start the pilot, and stay up while both live
#   pair          run the bridge in the foreground once, to scan the WhatsApp QR code (docker compose run --rm zevbot pair)
#   setup [args]  the setup wizard, writing /app/config/config.local.json (python -m zevbot.setup)
#   healthcheck   exit 0 when the bridge answers connected + logged in and the pilot is alive
#   anything else is executed as given, e.g.  claude auth login   or   claude auth status
# The config lives in the /app/config volume; the repo path config.local.json is a link to it. Exit codes of "run" follow
# scripts/start_all.sh: 2 STOP_BOT / ZEVBOT_KILL, 3 setup problem, 4 bridge not ready, 5 pilot failed.
set -u
REPO=/app/zevbot
CFG_DIR=/app/config
CFG="$CFG_DIR/config.local.json"
cd "$REPO" || exit 3
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }

bridge_port() {
  python3 -c 'import json,sys
b=(json.load(open(sys.argv[1],encoding="utf-8")).get("bridge") or {})
print(int(b.get("port",8080)))' "$CFG" 2>/dev/null || echo 8080
}

link_config() {
  if [ ! -w "$CFG_DIR" ]; then
    say "FAIL: $CFG_DIR is not writable by uid $(id -u). On Linux run once on the host:  sudo chown 10001:10001 docker-config"; return 1
  fi
  [ -f "$CFG" ] || { say "FAIL: no config yet. Create it with:  docker compose run --rm zevbot setup"; return 1; }
  ln -sfn "$CFG" "$REPO/config.local.json"
}

sync_back() {   # the panel saves with an atomic replace, which swaps the link for a plain file: keep that file
  if [ -f "$REPO/config.local.json" ] && [ ! -L "$REPO/config.local.json" ]; then
    cp -f "$REPO/config.local.json" "$CFG" && rm -f "$REPO/config.local.json" && ln -sfn "$CFG" "$REPO/config.local.json"
  fi
}

cmd="${1:-run}"
case "$cmd" in
  setup)
    shift
    exec python3 -m zevbot.setup --config "$CFG" "$@"
    ;;
  pair)
    link_config || exit 3
    PORT="$(bridge_port)"
    mkdir -p bridge_data/store
    say "pairing: scan the QR code with the bot's phone (WhatsApp > Linked devices) within 3 minutes; Ctrl+C when connected"
    cd bridge_data || exit 3
    exec env -u WHATSAPP_WEBHOOK_URL -u WHATSAPP_WEBHOOK_SECRET -u BRIDGE_LOG_MESSAGES \
      WA_BRIDGE_BIND=127.0.0.1 WHATSAPP_BRIDGE_PORT="$PORT" "$REPO/bin/whatsapp-bridge"
    ;;
  healthcheck)
    PORT="$(bridge_port)"
    python3 - "$PORT" <<'PY' || exit 1
import json, sys, urllib.request
h = json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{sys.argv[1]}/api/health", timeout=5))
sys.exit(0 if h.get("connected") and h.get("logged_in") else 1)
PY
    pid="$(cat "$REPO/state/pilot.pid" 2>/dev/null)"; [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
    exit $?
    ;;
  run)
    [ ! -e "$REPO/STOP_BOT" ] || { say "REFUSED: STOP_BOT exists in $REPO. Remove it to start."; exit 2; }
    [ "${ZEVBOT_KILL:-0}" != "1" ] || { say "REFUSED: ZEVBOT_KILL=1 is set."; exit 2; }
    link_config || exit 3
    [ -d "$REPO/bridge_data/store" ] || { say "FAIL: WhatsApp not paired yet. Run once:  docker compose run --rm zevbot pair"; exit 3; }
    claude --version >/dev/null 2>&1 || { say "FAIL: the claude CLI is missing from the image"; exit 3; }
    claude auth status --json 2>/dev/null | grep -q '"loggedIn": *true' \
      || say "WARNING: claude is not signed in; the bot cannot answer. Run once:  docker compose run --rm zevbot claude auth login"
    rm -f "$REPO/state/bridge.pid" "$REPO/state/pilot.pid"          # stale after a restart: the PIDs are from the old container
    "$REPO/scripts/start_all.sh" || exit $?
    ZEVBOT_PORT_PANEL=""
    if [ "${ZEVBOT_PANEL:-0}" = "1" ]; then
      # The panel refuses any address but 127.0.0.1, so it listens there; socat forwards the container's own interface to
      # it, and compose publishes that on the HOST's 127.0.0.1 only.
      PP="$(python3 -c 'import json,sys
p=(json.load(open(sys.argv[1],encoding="utf-8")).get("panel") or {}).get("port",8095);print(int(p))' "$CFG" 2>/dev/null || echo 8095)"
      nohup python3 -u -m zevbot.panel --host 127.0.0.1 --port "$PP" >> logs/panel.log 2>&1 &
      echo $! > state/panel.pid
      nohup socat "TCP-LISTEN:8096,fork,reuseaddr,bind=0.0.0.0" "TCP:127.0.0.1:$PP" >> logs/panel.log 2>&1 &
      say "panel on 127.0.0.1:$PP inside the container (host: http://127.0.0.1:$PP, see docs/DOCKER.md)"
    fi
    stop() { sync_back; "$REPO/scripts/stop_all.sh" >/dev/null 2>&1; pkill -P $$ 2>/dev/null; exit "${1:-0}"; }
    trap 'stop 0' TERM INT
    say "running; logs are in $REPO/logs (docker compose logs -f)"
    tail -n 0 -F logs/pilot.log logs/bridge.log 2>/dev/null &
    while :; do
      for n in bridge pilot; do
        pid="$(cat "$REPO/state/$n.pid" 2>/dev/null)"
        if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
          say "$n stopped; leaving so the container restarts"; stop 5
        fi
      done
      sleep 5 & wait $!
    done
    ;;
  *)
    exec "$@"
    ;;
esac
