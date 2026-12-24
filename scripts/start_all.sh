#!/usr/bin/env bash
# Linux / macOS twin of scripts/start_all.ps1: start the WhatsApp bridge (saved session), wait until it is connected,
# then start the pilot. No control panel and no watchdog here (see docs/QUICKSTART.md).
#
#   scripts/start_all.sh [--dry-run]
#
# Refuses if STOP_BOT exists. Safe to run twice: a process counts as running only when the PID in state/*.pid is alive
# AND its command line is ours. The bridge is bound to 127.0.0.1, the webhook variables are removed, and the start is
# refused for a bridge binary without the Zev Bot patch id (build it with scripts/build_bridge_patched.ps1 under pwsh).
# Exit: 0 ok, 2 STOP_BOT, 3 setup problem, 4 bridge not ready, 5 pilot failed.
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 3
DRY=0; [ "${1:-}" = "--dry-run" ] && DRY=1
CFG="$REPO/config.local.json"; BIN="$REPO/bin/whatsapp-bridge"; DATA="$REPO/bridge_data"
LOGS="$REPO/logs"; STATE="$REPO/state"; PATCH_ID="zevbot-bridge-patch-v3"; WAIT_S=180
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
plan() { printf 'PLAN: %s\n' "$*"; }

if [ -f "$REPO/.venv/bin/python" ]; then PY="$REPO/.venv/bin/python"; else PY="$(command -v python3 || command -v python || true)"; fi
[ -n "$PY" ] || { say "REFUSED: python 3.10+ not found"; exit 3; }
[ ! -e "$REPO/STOP_BOT" ] || { say "REFUSED: STOP_BOT exists. Delete it (rm STOP_BOT) to allow starting."; exit 2; }
[ -f "$CFG" ] || { say "REFUSED: config.local.json not found (cp config.example.json config.local.json)"; exit 3; }
PORT="$("$PY" -c 'import json,sys
b=json.load(open(sys.argv[1],encoding="utf-8")).get("bridge") or {}
p=int(b.get("port",8080)); assert b.get("host","127.0.0.1")=="127.0.0.1" and 0<p<65536
print(p)' "$CFG" 2>/dev/null)" || { say "REFUSED: config bridge.host must be 127.0.0.1 and bridge.port a valid port"; exit 3; }

cmdline_of() { if [ -r "/proc/$1/cmdline" ]; then tr '\0' ' ' < "/proc/$1/cmdline"; else ps -p "$1" -o command= 2>/dev/null; fi; }
alive() {   # alive <pidfile> <text the command line must contain>
  local pid; pid="$(cat "$1" 2>/dev/null)"
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && case "$(cmdline_of "$pid")" in *"$2"*) return 0;; esac
  return 1
}
healthy() {
  "$PY" - "$PORT" <<'EOF' 2>/dev/null
import json, sys, urllib.request
h = json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{sys.argv[1]}/api/health", timeout=3))
sys.exit(0 if h.get("connected") and h.get("logged_in") else 1)
EOF
}

if [ "$DRY" = 1 ]; then
  plan "bridge: $BIN (workdir bridge_data, WA_BRIDGE_BIND=127.0.0.1, port $PORT, webhook variables removed) -> logs/bridge.log"
  plan "wait up to $WAIT_S s for /api/health connected + logged_in, then check the port is not reachable on a LAN address"
  plan "pilot: $PY -u -m zevbot.pilot -> logs/pilot.log; PIDs in state/bridge.pid and state/pilot.pid"
  [ -f "$BIN" ] && grep -aq "$PATCH_ID" "$BIN" && plan "bridge binary carries the patch id: yes" || plan "bridge binary carries the patch id: NO (a real start would refuse)"
  plan "nothing was started (dry run)"; exit 0
fi

mkdir -p "$LOGS" "$STATE"
if alive "$STATE/bridge.pid" whatsapp-bridge; then
  say "bridge already running (pid $(cat "$STATE/bridge.pid")); not starting a second copy"
else
  [ -f "$BIN" ] || { say "FAIL: $BIN missing. Build it: pwsh scripts/build_bridge_patched.ps1 -Exe bin/whatsapp-bridge"; exit 3; }
  grep -aq "$PATCH_ID" "$BIN" || { say "FAIL: bridge binary is an UNPATCHED or OLDER build (needs $PATCH_ID); run pwsh scripts/build_bridge_patched.ps1 -Exe bin/whatsapp-bridge, then start_all.sh"; exit 3; }
  [ -d "$DATA/store" ] || { say "FAIL: never paired. Run once:  cd bridge_data && WA_BRIDGE_BIND=127.0.0.1 WHATSAPP_BRIDGE_PORT=$PORT ../bin/whatsapp-bridge   and scan the QR (Ctrl+C when connected)"; exit 3; }
  if "$PY" -c 'import socket,sys;s=socket.socket();s.settimeout(1);sys.exit(0 if s.connect_ex(("127.0.0.1",int(sys.argv[1])))==0 else 1)' "$PORT"; then
    say "FAIL: port $PORT is already in use by a process that is not our recorded bridge; not starting"; exit 4
  fi
  ( cd "$DATA" && env -u WHATSAPP_WEBHOOK_URL -u WHATSAPP_WEBHOOK_SECRET -u BRIDGE_LOG_MESSAGES \
      WA_BRIDGE_BIND=127.0.0.1 WHATSAPP_BRIDGE_PORT="$PORT" nohup "$BIN" >> "$LOGS/bridge.log" 2>&1 & echo $! > "$STATE/bridge.pid" )
  say "bridge started (pid $(cat "$STATE/bridge.pid")), waiting for health"
  sleep 1                                   # the new process must have exec'd before its command line can be checked
  ok=0; end=$((SECONDS + WAIT_S)); delay=1
  while [ "$SECONDS" -lt "$end" ]; do
    alive "$STATE/bridge.pid" whatsapp-bridge || { say "FAIL: bridge exited right after start (see logs/bridge.log)"; exit 4; }
    if healthy; then ok=1; break; fi
    sleep "$delay"; [ "$delay" -lt 15 ] && delay=$((delay * 2))
  done
  [ "$ok" = 1 ] || { say "FAIL: bridge not connected within $WAIT_S s (a QR may be needed: see docs/QUICKSTART.md); pilot not started"; exit 4; }
  if ! "$PY" -c 'import sys;from zevbot.bridge import bind_exposure;ok,why=bind_exposure(int(sys.argv[1]));print(why);sys.exit(0 if ok else 1)' "$PORT"; then
    kill "$(cat "$STATE/bridge.pid")" 2>/dev/null; say "FAIL: bridge port reachable from the LAN; bridge stopped"; exit 4
  fi
  say "bridge healthy: connected and logged in, loopback only"
fi

if alive "$STATE/pilot.pid" zevbot.pilot; then
  say "pilot already running (pid $(cat "$STATE/pilot.pid")); not starting a second copy"
else
  PYTHONIOENCODING=utf-8 PYTHONUTF8=1 nohup "$PY" -u -m zevbot.pilot >> "$LOGS/pilot.log" 2>&1 &
  echo $! > "$STATE/pilot.pid"; sleep 2
  alive "$STATE/pilot.pid" zevbot.pilot || { say "FAIL: pilot exited right after start (see logs/pilot.log)"; exit 5; }
  say "pilot started (pid $(cat "$STATE/pilot.pid"))"
fi
say "all up"
