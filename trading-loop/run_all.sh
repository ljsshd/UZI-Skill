#!/bin/bash
# Sequential swing-panel runs for tickers 2-10.
# Ticker 1 (300663) is already running in another session; wait for it first.
cd ~/workspace/uzi-skill || exit 1
PY=~/workspace/uzi-venv/bin/python
OUT=~/workspace/uzi-swing-top10

echo "Waiting for any running run.py (ticker 1) to finish..."
while pgrep -f "run.py 300663" >/dev/null; do sleep 20; done
echo "Ticker 1 process gone at $(date '+%H:%M:%S')"

for spec in "002242.SZ 002242" "603030.SH 603030" "000158.SZ 000158" "600410.SH 600410" "002261.SZ 002261" "600839.SH 600839" "002197.SZ 002197" "002771.SZ 002771" "002081.SZ 002081"; do
  set -- $spec
  ticker="$1"; code="$2"
  echo "=== START $ticker at $(date '+%H:%M:%S') ===" >> "$OUT/run_all.log"
  "$PY" run.py "$ticker" --swing --depth lite --no-browser --output-dir "$OUT/$code" > "$OUT/$code.log" 2>&1
  ec=$?
  echo "=== END $ticker exit=$ec at $(date '+%H:%M:%S') ===" >> "$OUT/run_all.log"
  if grep -q "Push2RateLimitError" "$OUT/$code.log"; then
    echo "Push2 rate limit seen for $ticker; sleeping 300s" >> "$OUT/run_all.log"
    sleep 300
  else
    sleep 60
  fi
done
echo "ALL DONE at $(date '+%H:%M:%S')" >> "$OUT/run_all.log"
