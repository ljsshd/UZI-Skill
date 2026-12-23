#!/bin/bash
# RETIRED 2026-12-04: the new daily loop no longer uses the Eastmoney
# hot-list pool (screen_live.py + run_evening.sh replace this). Kept for
# reference; do not wire into any cron.
# Daily morning refresh: Eastmoney hot-list top 10 at 09:00, swing panel per ticker.
# Same pattern as run_dec2.sh, generalized by date. Called by cron daily-morning-refresh.
# Usage: run_daily.sh [YYYY-MM-DD]  (default today)
DATE_ARG="${1:-$(date +%Y-%m-%d)}"
DATESTR=$(date -d "$DATE_ARG" +%Y%m%d)
cd ~/workspace/uzi-skill || exit 1
set -a; source ~/.uzi-skill/mx.env; source ~/.uzi-skill/xq.env; set +a
PY=~/workspace/uzi-venv/bin/python
OUT=~/workspace/uzi-swing-top10
LOG="$OUT/run_$DATESTR.log"
echo "=== DAILY REFRESH $DATE_ARG started at $(date '+%H:%M:%S') ===" | tee -a "$LOG"
"$PY" "$OUT/fetch_hotlist.py" "$DATE_ARG" 2>&1 | tee -a "$LOG"
if [ ! -f "$OUT/hotlist_${DATESTR}_0900.json" ]; then
  echo "FATAL: hotlist fetch failed, aborting (do not run panel on a stale list)" | tee -a "$LOG"
  exit 1
fi
TICKERS=$("$PY" -c "import json; d=json.load(open('$OUT/hotlist_${DATESTR}_0900.json')); print(' '.join(t['code']+'.'+t['market']+' '+t['code'] for t in d['top10']))")
set -- $TICKERS
while [ $# -ge 2 ]; do
  ticker="$1"; code="$2"; shift 2
  echo "=== START $ticker at $(date '+%H:%M:%S') ===" >> "$LOG"
  "$PY" run.py "$ticker" --swing --depth lite --no-browser --output-dir "$OUT/$code" > "$OUT/$code.$DATESTR.log" 2>&1
  ec=$?
  echo "=== END $ticker exit=$ec at $(date '+%H:%M:%S') ===" >> "$LOG"
  if grep -q "Push2RateLimitError" "$OUT/$code.$DATESTR.log"; then
    echo "Push2 rate limit seen for $ticker; sleeping 300s" >> "$LOG"
    sleep 300
  else
    sleep 60
  fi
done
echo "ALL DONE at $(date '+%H:%M:%S')" | tee -a "$LOG"
