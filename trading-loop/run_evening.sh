#!/bin/bash
# RETIRED 2026-12-07 -- replaced by afternoon_hybrid.py (hybrid loop:
# 14:31 intraday screen + UZI + afternoon buys). Kept for reference
# only; do not wire to cron.
#
# Evening loop (new daily loop): screen at 15:05 after close, then run the
# UZI swing panel (--depth lite) on the screened top 10, then extract the
# evening results. Called by the evening cron (Mon-Fri 15:05).
# Usage: run_evening.sh [YYYY-MM-DD]  (default today)
DATE_ARG="${1:-$(date +%Y-%m-%d)}"
DATESTR=$(date -d "$DATE_ARG" +%Y%m%d)
OUT=~/workspace/uzi-swing-top10
LOG="$OUT/evening_$DATESTR.log"
# 留痕 run logs: same stream mirrored to the goal hidden_files/logs/
HIDDEN=~/workspace/goals/gametrader-simulated-a-share-trading/hidden_files
LOG2="$HIDDEN/logs/evening_$DATESTR.log"
mkdir -p "$HIDDEN/logs"
PY=~/workspace/uzi-venv/bin/python
echo "=== EVENING $DATE_ARG started at $(date '+%H:%M:%S') ===" | tee -a "$LOG" "$LOG2"
"$PY" "$OUT/screen_live.py" "$DATE_ARG" 2>&1 | tee -a "$LOG" "$LOG2"
if [ ! -f "$OUT/screen_${DATESTR}.json" ]; then
  echo "FATAL: screen failed, aborting (do not run panel on a stale list)" | tee -a "$LOG" "$LOG2"
  exit 1
fi
cd ~/workspace/uzi-skill || exit 1
set -a; source ~/.uzi-skill/mx.env; source ~/.uzi-skill/xq.env; set +a
TICKERS=$("$PY" -c "import json; d=json.load(open('$OUT/screen_${DATESTR}.json')); print(' '.join(t['code']+'.'+t['market']+' '+t['code'] for t in d['top10']))")
if [ -z "$TICKERS" ]; then
  echo "No screened stocks today; writing empty evening file" | tee -a "$LOG" "$LOG2"
  "$PY" "$OUT/extract_evening.py" "$DATE_ARG" 2>&1 | tee -a "$LOG" "$LOG2"
  echo "ALL DONE at $(date '+%H:%M:%S')" | tee -a "$LOG" "$LOG2"
  exit 0
fi
set -- $TICKERS
while [ $# -ge 2 ]; do
  ticker="$1"; code="$2"; shift 2
  echo "=== START $ticker at $(date '+%H:%M:%S') ===" >> "$LOG"
  echo "=== START $ticker at $(date '+%H:%M:%S') ===" >> "$LOG2"
  "$PY" run.py "$ticker" --swing --depth lite --no-browser --output-dir "$OUT/$code" > "$OUT/$code.$DATESTR.evening.log" 2>&1
  ec=$?
  echo "=== END $ticker exit=$ec at $(date '+%H:%M:%S') ===" >> "$LOG"
  echo "=== END $ticker exit=$ec at $(date '+%H:%M:%S') ===" >> "$LOG2"
  # 留痕: fold the per-stock UZI run log into the evening run log
  { echo "--- UZI run log $ticker ($code.$DATESTR.evening.log) ---"; cat "$OUT/$code.$DATESTR.evening.log"; } >> "$LOG2"
  if grep -q "Push2RateLimitError" "$OUT/$code.$DATESTR.evening.log"; then
    echo "Push2 rate limit seen for $ticker; sleeping 300s" >> "$LOG"
    echo "Push2 rate limit seen for $ticker; sleeping 300s" >> "$LOG2"
    sleep 300
  else
    sleep 60
  fi
done
"$PY" "$OUT/extract_evening.py" "$DATE_ARG" 2>&1 | tee -a "$LOG" "$LOG2"
echo "ALL DONE at $(date '+%H:%M:%S')" | tee -a "$LOG" "$LOG2"
