#!/usr/bin/env bash
# Linux / macOS twin of scripts/stop_all.ps1: stop the pilot, then the bridge, using the PIDs in state/*.pid (the
# command line is checked first, nothing is ever killed by a name pattern).
#
#   scripts/stop_all.sh [--hard] [--dry-run]
#
# Graceful first (SIGINT, 20 s). A process still alive is left running and reported, unless --hard (SIGKILL).
# Creates nothing: to keep it from starting again also run  touch STOP_BOT  (remove it to allow starting).
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE="$REPO/state"; HARD=0; DRY=0
for a in "$@"; do case "$a" in --hard) HARD=1;; --dry-run) DRY=1;; esac; done
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
cmdline_of() { if [ -r "/proc/$1/cmdline" ]; then tr '\0' ' ' < "/proc/$1/cmdline"; else ps -p "$1" -o command= 2>/dev/null; fi; }
left=0
for item in "pilot:zevbot.pilot" "bridge:whatsapp-bridge"; do
  name="${item%%:*}"; want="${item#*:}"; f="$STATE/$name.pid"
  pid="$(cat "$f" 2>/dev/null)"
  if [ -z "$pid" ]; then say "$name: no PID recorded"; continue; fi
  if ! kill -0 "$pid" 2>/dev/null || ! case "$(cmdline_of "$pid")" in *"$want"*) true;; *) false;; esac; then
    say "$name: pid $pid not running (or not our process); nothing to stop"; rm -f "$f"; continue
  fi
  if [ "$DRY" = 1 ]; then say "PLAN: stop $name pid $pid gracefully$([ "$HARD" = 1 ] && echo ', then force (--hard)')"; continue; fi
  kill -INT "$pid" 2>/dev/null
  for _ in $(seq 1 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
  if kill -0 "$pid" 2>/dev/null; then
    if [ "$HARD" = 1 ]; then kill -KILL "$pid" 2>/dev/null; say "$name force-stopped (--hard)"; rm -f "$f"
    else say "$name (pid $pid) did not stop in 20 s; left running. Re-run with --hard to force."; left=$((left + 1)); fi
  else say "$name stopped gracefully"; rm -f "$f"; fi
done
[ "$left" -eq 0 ]
