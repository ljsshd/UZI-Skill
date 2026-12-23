"""Fetch the Eastmoney popularity top-10 (emappdata stockrank + Tencent quotes).

RETIRED 2026-12-04: the new daily loop no longer uses the Eastmoney
hot-list pool (screen_live.py + run_evening.sh replace this). Kept for
reference; do not wire into any cron.

Usage:
  python3 ~/workspace/uzi-swing-top10/fetch_hotlist.py [YYYY-MM-DD]

Writes ~/workspace/uzi-swing-top10/hotlist_YYYYMMDD_0900.json in the same
shape as the Dec 2 snapshot, and prints "TICKER CODE" lines for run_daily.sh.

Price source is Tencent qt.gtimg.cn (push2 is rate-limited/flaky and Sina
returns 403 from this machine). At 09:00 pre-open the Tencent price field
carries the previous close / indicative price, same as the Dec 2 snapshot.
"""
import json
import os
import sys
import time
from datetime import date, datetime, timezone, timedelta

import requests

OUT_DIR = "/home/hatch/workspace/uzi-swing-top10"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
CST = timezone(timedelta(hours=8))


def market_of(code):
    if code.startswith("6"):
        return "SH"
    if code.startswith(("0", "3")):
        return "SZ"
    return "BJ"


def fetch_rank():
    payload = {"appId": "appId01", "globalId": "786e4c21-70dc-435a-93bb-38",
               "marketType": "", "pageNo": 1, "pageSize": 100}
    last = None
    for _ in range(2):
        try:
            r = requests.post(
                "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
                json=payload, timeout=30, headers=UA)
            data = r.json().get("data") or []
            if data:
                return sorted(data, key=lambda x: x["rk"])[:10]
        except Exception as e:
            last = e
        time.sleep(5)
    raise RuntimeError(f"emappdata stockrank failed: {last}")


def fetch_prices(symbols):
    """symbols: list like ['sz000158', 'sh600410']. Returns {code: (price, prev_close)}."""
    out = {}
    # batch first, then per-symbol fallback
    batches = [symbols] + [[s] for s in symbols]
    for batch in batches:
        missing = [s for s in batch if s[2:] not in out]
        if not missing:
            continue
        try:
            r = requests.get("https://qt.gtimg.cn/q=" + ",".join(missing),
                             timeout=45, headers=UA)
            for chunk in r.text.strip().split(";"):
                chunk = chunk.strip()
                if not chunk or "=" not in chunk:
                    continue
                body = chunk.split("=", 1)[1].strip().strip('"')
                f = body.split("~")
                if len(f) < 5:
                    continue
                code, price, prev = f[2], f[3], f[4]
                try:
                    out[code] = (float(price), float(prev))
                except ValueError:
                    pass
        except Exception:
            time.sleep(5)
    return out


def main():
    today = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    d = date.fromisoformat(today)
    datestr = d.strftime("%Y%m%d")
    now_cst = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")

    rank = fetch_rank()
    symbols = []
    for item in rank:
        sc = item["sc"]  # e.g. SH600410 / SZ000158
        code = sc[2:]
        prefix = "sh" if sc.startswith("SH") else "sz" if sc.startswith("SZ") else "bj"
        symbols.append(prefix + code)
    prices = fetch_prices(symbols)

    top10 = []
    for i, item in enumerate(rank, 1):
        sc = item["sc"]
        code = sc[2:]
        price, prev = prices.get(code, (None, None))
        change = round(price - prev, 2) if price is not None and prev else None
        pct = round((price / prev - 1) * 100, 2) if price is not None and prev else None
        top10.append({
            "rank": i, "code": code, "market": market_of(code),
            "name": "", "price_dec1_close": price, "change": change, "pct_dec1": pct,
        })
    # names come from Tencent too; fill them from the rank call is impossible,
    # so re-read names from Tencent response is skipped: use push2-free lookup
    # via Tencent full quote parse (name is field 1). Re-fetch names if empty.
    if any(not t["name"] for t in top10):
        try:
            r = requests.get("https://qt.gtimg.cn/q=" + ",".join(symbols),
                             timeout=45, headers=UA)
            names = {}
            for chunk in r.text.strip().split(";"):
                chunk = chunk.strip()
                if "=" not in chunk:
                    continue
                f = chunk.split("=", 1)[1].strip().strip('"').split("~")
                if len(f) > 2:
                    names[f[2]] = f[1]
            for t in top10:
                t["name"] = names.get(t["code"], "")
        except Exception:
            pass

    doc = {
        "fetched_at_cst": now_cst,
        "source": "Eastmoney stockrank getAllCurrentList (emappdata) + Tencent qt.gtimg.cn quotes",
        "note": "09:00 pre-open snapshot; price field is prev close / indicative until open.",
        "top10": top10,
    }
    path = f"{OUT_DIR}/hotlist_{datestr}_0900.json"
    if os.path.exists(path):
        bak = path + ".bak-" + datetime.now(CST).strftime("%H%M%S")
        os.rename(path, bak)
        print(f"backed up existing file to {bak}")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    print(f"wrote {path}")
    for t in top10:
        print(f"{t['code']}.{t['market']} {t['code']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
