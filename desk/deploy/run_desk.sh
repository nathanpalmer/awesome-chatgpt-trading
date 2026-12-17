#!/usr/bin/env bash
# Picker -> desk, in a clean container (Dokploy). Paper only: --paper prints the order and never sends it.
# State lives on the /data volume: picks.csv, reports/ (+ journal.csv), Vibe-Trading home, Codex login.
# Keys come from the container environment; they are never echoed.
#
# Env: BACKEND=api|codex  MODE_FLAGS=""(full)|--fast|--deep  OTA_VIBE_MAX_ITER_FAST=15 (Vibe steps with --fast)  TOP=3  CAPITAL=10000
#      RUN_NOW=1 (run at start; the daily run skips a day that already ran)  DAILY=0|1  RUN_AT_UTC=21:30 (weekdays; skipped when the market had no bar today)
set -uo pipefail

REPO=${REPO:-https://github.com/51bodila/awesome-chatgpt-trading.git}
SHA=${SHA:-8c9a1d2}
BACKEND=${BACKEND:-api}
MODE_FLAGS=${MODE_FLAGS:-}
TOP=${TOP:-3}
CAPITAL=${CAPITAL:-10000}
RUN_NOW=${RUN_NOW:-1}
DAILY=${DAILY:-0}
RUN_AT_UTC=${RUN_AT_UTC:-21:30}
DATA=/data
export VIBE_TRADING_HOME=$DATA/vibe CODEX_HOME=$DATA/codex
mkdir -p "$DATA/reports" "$VIBE_TRADING_HOME" "$CODEX_HOME"

log() { printf '\n===== %s  %s\n' "$(date -u +%FT%H:%M:%SZ)" "$*"; }

log "system deps"
apt-get update -qq && apt-get install -y -qq python3-venv python3-pip git >/dev/null || exit 1
npm install -g -s @openai/codex@latest >/dev/null 2>&1 || echo "codex CLI install failed (only the codex backend needs it)"
python3 --version; node --version; codex --version 2>/dev/null

log "clone $REPO @ $SHA"
[ -d /app/.git ] || git clone -q "$REPO" /app
git -C /app checkout -q "$SHA" || exit 1
git -C /app log -1 --oneline
cd /app/desk

log "install (desk/install.sh)"
sh install.sh >/tmp/install.log 2>&1 || { tail -40 /tmp/install.log; exit 1; }
echo "ok (log: /tmp/install.log)"

# The fix for the Hermes failure: any python3/python/pip the Vibe agent reaches for is the Vibe venv (pandas, numpy).
export PATH="/app/desk/.tools/vibe/bin:$PATH"
python3 -c 'import sys, pandas, numpy; print(sys.executable, "pandas", pandas.__version__)'

# Paper only, belt and braces.
export OTA_ENABLE_LIVE=no
unset ALPACA_LIVE_KEY ALPACA_LIVE_SECRET
API_KEY_SAVED=${OPENAI_API_KEY:-}

log "doctor"
.venv/bin/openai-tradingagents doctor

pick_backend() {
  # codex needs both ChatGPT logins (Codex CLI + Vibe-Trading's own); without them, fall back to the API key.
  RUN_BACKEND=$BACKEND
  export OPENAI_API_KEY=$API_KEY_SAVED
  if [ "$BACKEND" = codex ]; then
    if codex login status >/dev/null 2>&1 && [ -s "$VIBE_TRADING_HOME/auth/openai-codex.json" ]; then
      unset OPENAI_API_KEY  # the desk prefers the API whenever this is set
    else
      echo "codex backend needs codex login AND vibe-login; falling back to api for this run"; RUN_BACKEND=api
    fi
  fi
}

run_once() {
  pick_backend
  log "picker (S&P 500, momentum + reversal, top $TOP each)"
  TICKERS=$(python3 /opt/deploy/picker.py pick --out "$DATA" --top "$TOP") || { echo "picker failed"; return 1; }
  ASOF=$(tail -1 "$DATA/picks.csv" | cut -d, -f1)
  if [ "$ASOF" != "$(date -u +%F)" ]; then echo "latest bar is $ASOF, not today: market closed, skipping"; return 0; fi
  echo "tickers: $TICKERS"
  START=$(date +%s)
  for T in $TICKERS; do
    log "desk $T --backend $RUN_BACKEND ${MODE_FLAGS:-(full mode)} --capital $CAPITAL"
    .venv/bin/openai-tradingagents "$T" --backend "$RUN_BACKEND" $MODE_FLAGS --capital "$CAPITAL" --out "$DATA/reports"
    echo "exit=$?"
    .venv/bin/openai-tradingagents "$T" --paper --out "$DATA/reports" | head -3
  done
  log "cost and time for this run"
  # The report's **Total** row is only the desk's own calls; Vibe-Trading and committee rows come on top.
  find "$DATA/reports" -name '*.md' -newermt "@$START" ! -name '*datapack*' | sort | python3 -c '
import os, sys
grand = 0
for f in map(str.strip, sys.stdin):
    vibe = com = desk = 0.0
    for l in open(f, encoding="utf-8"):
        c = [x.strip().strip("*") for x in l.split("|")]
        try:
            if l.startswith("| Vibe"): vibe = float(c[7])
            elif l.startswith("| Investment"): com = float(c[7])
            elif l.startswith("| **Total**"): desk = float(c[5])
        except (IndexError, ValueError): pass
    grand += vibe + com + desk
    print(f"{os.path.basename(f):32s} vibe {vibe:5.2f}  committee {com:5.2f}  desk {desk:5.2f}  all {vibe+com+desk:5.2f} USD")
print(f"run total {grand:.2f} USD at list price (0 on the codex backend: plan usage, not billed)")'
  log "picker baseline vs desk (fills in as picks age)"
  python3 /opt/deploy/picker.py score --out "$DATA" 2>&1 | tail -25
  date -u +%F > "$DATA/last_run"
}

[ "$RUN_NOW" = 1 ] && run_once

if [ "$DAILY" = 1 ]; then
  while true; do
    now=$(date -u +%s); next=$(date -u -d "today $RUN_AT_UTC" +%s)
    [ "$next" -le "$now" ] && next=$(date -u -d "tomorrow $RUN_AT_UTC" +%s)
    while [ "$(date -u -d "@$next" +%u)" -gt 5 ]; do next=$((next + 86400)); done
    log "next run $(date -u -d "@$next" +%FT%H:%MZ)"
    sleep $((next - now))
    # A manual run (RUN_NOW=1) earlier the same day replaces the scheduled one.
    if [ "$(cat "$DATA/last_run" 2>/dev/null)" = "$(date -u +%F)" ]; then log "already ran today; skipping"; continue; fi
    run_once
  done
fi

log "idle; container stays up for inspection"
sleep infinity
