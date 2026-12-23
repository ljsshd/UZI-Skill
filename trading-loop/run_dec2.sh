#!/bin/bash
# Dec 2 morning refresh: Eastmoney hot-list top 10 as of 2026-12-02 ~09:04 CST.
# Sequential swing-panel runs, same pattern as run_all.sh, with Dec 1 fixes in tree:
# MX_APIKEY (old platform) + XUEQIU_TOKEN sourced from ~/.uzi-skill/*.env
cd ~/workspace/uzi-skill || exit 1
set -a; source ~/.uzi-skill/mx.env; source ~/.uzi-skill/xq.env; set +a
PY=~/workspace/uzi-venv/bin/python
OUT=~/workspace/uzi-swing-top10
for spec in "000158.SZ 000158" "002261.SZ 002261" "600111.SH 600111" "600392.SH 600392" "000831.SZ 000831" "600410.SH 600410" "000823.SZ 000823" "002197.SZ 002197" "002585.SZ 002585" "002242.SZ 002242"; do
  set -- $spec
  ticker="$1"; code="$2"
  echo "=== START $ticker at $(date '+%H:%M:%S') ===" >> "$OUT/run_dec2.log"
  "$PY" run.py "$ticker" --swing --depth lite --no-browser --output-dir "$OUT/$code" > "$OUT/$code.dec2.log" 2>&1
  ec=$?
  echo "=== END $ticker exit=$ec at $(date '+%H:%M:%S') ===" >> "$OUT/run_dec2.log"
  if grep -q "Push2RateLimitError" "$OUT/$code.dec2.log"; then
    echo "Push2 rate limit seen for $ticker; sleeping 300s" >> "$OUT/run_dec2.log"
    sleep 300
  else
    sleep 60
  fi
done
echo "ALL DONE at $(date '+%H:%M:%S')" >> "$OUT/run_dec2.log"
