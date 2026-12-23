#!/bin/bash
# Resume after service restart killed the driver mid-ticker-8 (002197).
# Remaining: 002197, 002771, 002081.
cd ~/workspace/uzi-skill || exit 1
PY=~/workspace/uzi-venv/bin/python
OUT=~/workspace/uzi-swing-top10

for spec in "002197.SZ 002197" "002771.SZ 002771" "002081.SZ 002081"; do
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
