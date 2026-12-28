#!/usr/bin/env python3
"""Verify 2026-12-25 gap rows auto-settled (Pi方案 2026-12-28, Taro批准).

Run after 2026-12-29 15:45 ledger. If the 6 gap stocks are still
gap_pending, backfill each one minimally (akshare/Sina per-stock daily
via hybrid_common.fetch_daily_rows, only missing dates), log source and
date idempotently, then rerun score60_ledger.py and re-check.
Never marks a row settled by hand; settlement only comes from the
ledger recomputing on real bars. Bookkeeping/cache only, no orders.
"""
import json
import os
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hybrid_common as hc  # noqa: E402

HIDDEN = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "../goals/gametrader-simulated-a-share-trading/hidden_files")
LEDGER = os.path.join(HIDDEN, "full_sample_ledger.json")
BACKFILL_LOG = os.path.join(HIDDEN, "gap_backfill_log.jsonl")
TARGET_DATE = "2026-12-25"
TARGET_CODES = ["000831", "002338", "300237", "301141", "600562", "688077"]


def gap_codes():
    with open(LEDGER, encoding="utf-8") as f:
        data = json.load(f)
    pend = data.get("summary", {}).get("pendingSettlement", {})
    return {r["code"] for r in pend.get("gapRows", [])
            if r.get("date") == TARGET_DATE}


def already_logged(code):
    if not os.path.exists(BACKFILL_LOG):
        return False
    with open(BACKFILL_LOG, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if (rec.get("code") == code
                    and rec.get("targetDate") == TARGET_DATE
                    and rec.get("result") == "backfilled"):
                return True
    return False


def log(rec):
    os.makedirs(HIDDEN, exist_ok=True)
    with open(BACKFILL_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    today = now.strftime("%Y-%m-%d")
    still = [c for c in TARGET_CODES if c in gap_codes()]
    settled = [c for c in TARGET_CODES if c not in still]
    print(f"GAP-VERIFY {today}: {TARGET_DATE} target settled "
          f"{len(settled)}/{len(TARGET_CODES)} {settled}; "
          f"still gap {still}")
    if not still:
        print("GAP-VERIFY OK: all auto-settled, no backfill needed")
        return 0
    for code in still:
        if already_logged(code):
            print(f"GAP-BACKFILL {code}: already backfilled before, "
                  f"skip (idempotent)")
            continue
        rows = hc.fetch_daily_rows(code, "2026-12-26", today)
        got = sorted(d for d in rows if d > TARGET_DATE)
        rec = {"code": code, "targetDate": TARGET_DATE,
               "checkedAt": now.isoformat(timespec="seconds"),
               "source": "akshare-sina-per-stock",
               "fetchedDates": got,
               "result": "backfilled" if got else "no_data"}
        log(rec)
        print(f"GAP-BACKFILL {code}: source=akshare-sina-per-stock "
              f"dates={got} result={rec['result']}")
    r = subprocess.run(
        [sys.executable,
         os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "score60_ledger.py")],
        capture_output=True, text=True, timeout=900)
    print(r.stdout[-2000:])
    if r.returncode != 0:
        print(f"GAP-VERIFY FAIL: ledger rerun exit {r.returncode}: "
              f"{r.stderr[-500:]}")
        return 1
    still2 = [c for c in TARGET_CODES if c in gap_codes()]
    print(f"GAP-VERIFY after backfill: still gap {still2}")
    return 0 if not still2 else 1


if __name__ == "__main__":
    raise SystemExit(main())
