#!/usr/bin/env python3
"""Nightly daily-close cache warm (prepared 2026-12-08, not yet live).

After the close on a trading day, sweep the full Sina A-share spot
lists (same endpoint screen_intraday.fetch_gainers_sina uses daily)
and merge today's OHLC into the per-code daily cache
(hybrid_common.DAILY_DIR/{code}.json). Next day's 14:30 screen then
finds prev2 closes already cached for every code, so the serial
240s prefetch in screen_intraday normally has nothing to fetch.

Safety:
- Refuses to run before 15:05 Asia/Shanghai (intraday `trade` is a
  partial bar and must not poison the cache) and on non-trading days.
- Idempotent: a code whose cache already holds today's close is
  left untouched.
- Loud failure: fewer than MIN_CODES rows swept -> exit 1, no
  partial write is treated as success (writes already merged are
  valid closes; the exit code signals the sweep was incomplete).
- No credentials, no orders, no MX quota use.
"""
import os
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hybrid_common as hc  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0"}
MIN_CODES = 4000
NODES = ("hs_a", "bj_a")


def sweep_sina_spot():
    """All A-share spot rows from Sina node lists: {code: row}."""
    import requests

    out = {}
    for node in NODES:
        page = 1
        while page <= 80:
            params = {"page": page, "num": 100, "sort": "changepercent",
                      "asc": 0, "node": node, "symbol": "", "_solt": 2}
            r = requests.get(
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/"
                "json_v2.php/Market_Center.getHQNodeData",
                params=params, timeout=45, headers=UA)
            rows = r.json()
            if not isinstance(rows, list) or not rows:
                break
            for row in rows:
                try:
                    code = str(row["code"]).zfill(6)
                    close = float(row["trade"])
                except (KeyError, ValueError, TypeError):
                    continue
                if close <= 0:
                    continue
                out[code] = {
                    "open": float(row.get("open") or close),
                    "high": float(row.get("high") or close),
                    "low": float(row.get("low") or close),
                    "close": close,
                }
            if len(rows) < 100:
                break
            page += 1
            time.sleep(0.3)
    return out


def merge_close(code6, date, ohlc):
    """Merge one day's OHLC into the code's cache file. Returns
    'written' or 'already'."""
    os.makedirs(hc.DAILY_DIR, exist_ok=True)
    path = os.path.join(hc.DAILY_DIR, f"{code6}.json")
    data = hc.load_json(path) or {"code": code6, "src": "sina-warm", "rows": []}
    by = {r["date"]: r for r in data.get("rows", [])}
    existing = by.get(date)
    if existing and abs(float(existing.get("close", 0)) - ohlc["close"]) < 1e-9:
        return "already"
    by[date] = {"date": date, **ohlc}
    data["rows"] = [by[d] for d in sorted(by)]
    hc.save_json(path, data)
    return "written"


def main(now=None):
    now = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    today = now.strftime("%Y-%m-%d")
    if now.hour * 60 + now.minute < 15 * 60 + 5:
        print(f"WARM-REFUSED {today}: before 15:05 CST, intraday bars "
              f"must not enter the daily cache")
        return 2
    days = hc.load_calendar()
    if not hc.is_trading_day(today, days):
        print(f"WARM-SKIP {today}: non-trading day")
        return 0
    t0 = time.time()
    spot = sweep_sina_spot()
    written = already = 0
    for code, ohlc in spot.items():
        if merge_close(code, today, ohlc) == "written":
            written += 1
        else:
            already += 1
    print(f"WARM {today}: swept {len(spot)} codes, wrote {written}, "
          f"already cached {already} [{time.time() - t0:.0f}s]")
    if len(spot) < MIN_CODES:
        print(f"WARM-FAIL {today}: only {len(spot)} codes (< {MIN_CODES}); "
              f"sweep incomplete, tomorrow's prefetch cap still applies")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
