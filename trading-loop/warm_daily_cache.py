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
import json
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
# Pi方案 2026-12-28 (Taro批准): 失败有限重试, 最多额外2次, 间隔3-5分钟,
# 每次留痕; 重试只治瞬时失败, 不新增数据源. 环境变量仅供沙盒测试缩短间隔.
MAX_RETRIES = 2
RETRY_INTERVAL_SEC = int(os.environ.get("WARM_RETRY_INTERVAL_SEC", "240"))
ATTEMPT_LOG = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "../goals/gametrader-simulated-a-share-trading/hidden_files",
    "warm_cache_attempts.jsonl")


def log_attempt(rec):
    """Append one attempt trace (time/status/error/result). Never raises."""
    try:
        os.makedirs(os.path.dirname(ATTEMPT_LOG), exist_ok=True)
        with open(ATTEMPT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        print(f"WARM-LOG-WARN: {str(e)[:100]}")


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
            try:
                rows = r.json()
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(
                    f"sina node={node} page={page} http={r.status_code} "
                    f"json_parse_failed: {type(e).__name__}: {str(e)[:80]}; "
                    f"body[:120]={r.text[:120]!r}") from e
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
    # 有限重试: 首跑 + 最多 MAX_RETRIES 次; 每次尝试留痕, 失败仍告警.
    for attempt in range(1, MAX_RETRIES + 2):
        started = datetime.now(ZoneInfo("Asia/Shanghai"))
        t0 = time.time()
        try:
            spot = sweep_sina_spot()
            written = already = 0
            for code, ohlc in spot.items():
                if merge_close(code, today, ohlc) == "written":
                    written += 1
                else:
                    already += 1
            ok = len(spot) >= MIN_CODES
            log_attempt({
                "date": today, "attempt": attempt,
                "startedAt": started.isoformat(timespec="seconds"),
                "status": "ok" if ok else "incomplete",
                "swept": len(spot), "written": written,
                "already": already, "error": None,
                "seconds": round(time.time() - t0, 1)})
            print(f"WARM {today}: attempt {attempt} swept {len(spot)} "
                  f"codes, wrote {written}, already cached {already} "
                  f"[{time.time() - t0:.0f}s]")
            if ok:
                return 0
            print(f"WARM-FAIL {today}: attempt {attempt} only {len(spot)} "
                  f"codes (< {MIN_CODES}); sweep incomplete")
        except Exception as e:  # noqa: BLE001
            log_attempt({
                "date": today, "attempt": attempt,
                "startedAt": started.isoformat(timespec="seconds"),
                "status": "error", "swept": None, "written": None,
                "already": None,
                "error": f"{type(e).__name__}: {str(e)[:300]}",
                "seconds": round(time.time() - t0, 1)})
            print(f"WARM-FAIL {today}: attempt {attempt} error: "
                  f"{type(e).__name__}: {str(e)[:200]}")
        if attempt <= MAX_RETRIES:
            print(f"WARM-RETRY {today}: retry {attempt}/{MAX_RETRIES} "
                  f"in {RETRY_INTERVAL_SEC}s")
            time.sleep(RETRY_INTERVAL_SEC)
    print(f"WARM-FAIL {today}: all {MAX_RETRIES + 1} attempts failed; "
          f"tomorrow's screen falls back to live fetch")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
