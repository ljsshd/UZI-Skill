"""Intraday 14:31 screen for the hybrid loop (2026-12-07).

Same Douyin-rule funnel as screen_live.py (identical stage semantics,
funnel schema, and MA5 definition), but run live at ~14:31 on
intraday prices instead of after the close:
  A) gainers band: current gain in [+3%, +9.9%] (Sina changepercent
     AND trade/settlement gain both in band).
  B) first-day-up: current price > yesterday close (Sina `settlement`
     = yesterday close) AND yesterday close <= day-before close
     (daily cache + akshare fetch fallback that refreshes the cache).
  C) 10-min check at the 14:30 bar: MA5(14:30 bar) > MA5(previous
     bar) AND close_1430 > MA5 AND gain1430 in [3%, 9.9%]. The 14:30
     bar is awaited (retry until ~14:34) since the screen starts at
     14:31.
Rank by gain1430 desc, top 10 -> screen_YYYYMMDD.json (same schema
as screen_live.py). Target completion <= 14:40.

Usage: uzi-venv/bin/python screen_intraday.py [--date YYYY-MM-DD]
Run log: hidden_files/logs/screen_YYYYMMDD.log
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402

CACHE = os.path.join(BASE, "backtest_cache")
MINUTE_DIR = os.path.join(CACHE, "minute_live")
CST = hc.CST
UA = hc.UA

BJ_COVERAGE_NOTE = ("BJ (Beijing) excluded at screen by explicit filter "
                    "(Taro 2026-12-07: high account threshold; BJ data "
                    "sparse in UZI sources, simulator trading support "
                    "unverified)")
RULE = "first-day-up + gain 3-9.9% + 10-min MA5 up at 14:30 + 14:30 gain 3-9.9%"


def _prefix(code6: str) -> str:
    return hc._prefix(code6)


def _is_bj(code6: str) -> bool:
    """Beijing Stock Exchange codes: 920xxx (new) and 43/83/87/88xxxx."""
    return code6.startswith(("920", "83", "87", "88", "43"))


# ---------------------------------------------------------------------------
# Live fetchers (injectable for sandbox tests)
# ---------------------------------------------------------------------------

def fetch_gainers_sina(band_rejects=None):
    """All SH/SZ gainers with current gain in [+3%, +9.9%] (intraday).
    Mirrors screen_live.fetch_gainers_sina; band rejects are appended
    to band_rejects when given."""
    import requests

    out = []
    seen = set()
    for node in ("hs_a", "bj_a"):
        page = 1
        while page <= 25:
            params = {"page": page, "num": 100, "sort": "changepercent", "asc": 0,
                      "node": node, "symbol": "", "_solt": 2}
            try:
                r = requests.get(
                    "https://vip.stock.finance.sina.com.cn/quotes_service/api/"
                    "json_v2.php/Market_Center.getHQNodeData",
                    params=params, timeout=45, headers=UA)
                rows = r.json()
            except Exception as e:  # noqa: BLE001
                print(f"Sina gainers {node} page {page} failed: {str(e)[:80]}")
                break
            if not isinstance(rows, list) or not rows:
                break
            last_pct = None
            for row in rows:
                try:
                    pct = float(row["changepercent"])
                    last_pct = pct
                    code = str(row["code"]).zfill(6)
                    if code in seen:
                        continue
                    trade = float(row["trade"])
                    settle = float(row["settlement"])
                except (KeyError, ValueError, TypeError):
                    continue
                seen.add(code)
                gain = trade / settle - 1 if settle else None
                g = {"code": code, "name": row["name"], "trade": trade,
                     "settlement": settle, "changepercent": pct,
                     "market": hc.market_of(code),
                     "is_st": "ST" in str(row["name"]).upper()}
                if 3.0 <= pct <= 9.9 and gain is not None and 0.03 <= gain <= 0.099:
                    out.append(g)
                elif band_rejects is not None and pct >= 3.0:
                    band_rejects.append({**g, "reason": "gain_out_of_band",
                                         "detail": f"pct {pct:.2f}, trade/settlement "
                                                   f"gain {None if gain is None else round(gain * 100, 2)}"})
            if last_pct is not None and last_pct < 3.0:
                break
            page += 1
            time.sleep(0.3)
    return out


def fetch_minute_live(code6, today, datestr, refresh=False):
    """Today's 10-min bars via akshare (Sina) as {timestamp: close}.
    Cache file format matches screen_live ({"code","rows":[...]}); a
    cached doc is reused only when it already contains today's 14:30
    bar (intraday runs before 14:30 must not poison the cache)."""
    os.makedirs(os.path.join(MINUTE_DIR, datestr), exist_ok=True)
    path = os.path.join(MINUTE_DIR, datestr, f"{code6}.json")
    if not refresh and os.path.exists(path):
        doc = hc.load_json(path, {}) or {}
        rows = doc.get("rows") or []
        if any(str(r.get("day")) == f"{today} 14:30:00" for r in rows):
            return {str(r["day"]): float(r["close"]) for r in rows}
    import akshare as ak

    df = ak.stock_zh_a_minute(symbol=_prefix(code6), period="10", adjust="")
    rows = []
    bars = {}
    for _, r in df.iterrows():
        day = str(r["day"])
        rows.append({"day": day, "open": float(r["open"]), "close": float(r["close"]),
                     "high": float(r["high"]), "low": float(r["low"])})
        bars[day] = float(r["close"])
    hc.save_json(path, {"code": code6, "rows": rows})
    return bars


def minute_with_1430(code6, today, datestr, minute_fn, sleep_fn, attempts=3):
    """Fetch minute bars, retrying (60s apart) until the 14:30 bar
    exists -- the screen starts at 14:31 and Sina may lag a minute."""
    bars = {}
    for i in range(attempts):
        bars = minute_fn(code6, today, datestr, refresh=(i > 0))
        if f"{today} 14:30:00" in bars:
            return bars
        if i < attempts - 1:
            print(f"  minute {code6}: 14:30 bar not yet present "
                  f"(attempt {i + 1}/{attempts}); waiting 60s")
            sleep_fn(60)
    return bars


# ---------------------------------------------------------------------------
# Screen core (funnel schema identical to screen_live.py)
# ---------------------------------------------------------------------------

def _funnel_entry(g, stage, outcome, reason=None, rank=None, gain_1430=None,
                  prev_close=None, detail=None):
    return {"code": g["code"], "name": g["name"], "market": g.get("market")
            or hc.market_of(g["code"]), "is_st": g.get("is_st", False),
            "stage": stage, "outcome": outcome, "reason": reason,
            "rank": rank,
            "gain_close": (round(g["trade"] / g["settlement"] - 1, 4)
                           if g.get("settlement") else None),
            "gain_1430": gain_1430, "close": g.get("trade"),
            "prev_close": prev_close, "detail": detail, "tie_break": None}


PREFETCH_CAP_S = 240  # serial day-before-close prefetch budget (s)


def run_screen(today, gainers_fn=None, minute_fn=None, close_fn=None,
               sleep_fn=None, days=None):
    """Run the intraday funnel for `today`. Returns the screen doc
    (same schema as screen_live.py) or None on a non-trading day."""
    live_closes = close_fn is None
    gainers_fn = gainers_fn or fetch_gainers_sina
    minute_fn = minute_fn or fetch_minute_live
    close_fn = close_fn or hc.daily_closes
    sleep_fn = sleep_fn or time.sleep
    days = days if days is not None else hc.load_calendar()
    if not hc.is_trading_day(today, days):
        print(f"NON_TRADING_DAY {today}")
        return None
    datestr = today.replace("-", "")
    prev = hc.prev_trading_day(today, days)
    prev2 = hc.prev_trading_day(prev, days)
    t0 = time.time()
    print(f"Intraday screen {today} (prev {prev}, prev2 {prev2})")

    band_rejects = []
    gainers = gainers_fn(band_rejects)
    print(f"Gainers +3..+9.9%: {len(gainers)} (band rejects {len(band_rejects)}) "
          f"[{time.time() - t0:.0f}s]")
    funnel = {}
    for g in band_rejects:
        funnel[g["code"]] = _funnel_entry(g, "band", "rejected",
                                          "gain_out_of_band",
                                          detail=g.get("detail"))
    for g in gainers:
        funnel[g["code"]] = _funnel_entry(g, "ab", "pending")

    # BJ excluded at screen (Taro 2026-12-07). Recorded in the funnel
    # with reason bj_excluded, never silently dropped.
    bj_kept, bj_excluded = [], 0
    for g in gainers:
        if _is_bj(g["code"]):
            bj_excluded += 1
            funnel[g["code"]] = _funnel_entry(
                g, "bj", "rejected", "bj_excluded",
                detail="Beijing Stock Exchange excluded at screen")
        else:
            bj_kept.append(g)
    gainers = bj_kept
    if bj_excluded:
        print(f"BJ excluded at screen: {bj_excluded} "
              f"[{time.time() - t0:.0f}s]")

    # ST excluded at screen (2026-12-07): the buy gate already skips ST,
    # so scoring an ST stock only wastes a top-10 slot and UZI time.
    # Recorded in the funnel with reason st_excluded, never silently
    # dropped. The buy-time ST gate stays as a second line of defence.
    st_kept, st_excluded = [], 0
    for g in gainers:
        if g.get("is_st", "ST" in str(g.get("name", "")).upper()):
            st_excluded += 1
            funnel[g["code"]] = _funnel_entry(
                g, "st", "rejected", "st_excluded",
                detail="ST excluded at screen (buy gate also excludes ST)")
        else:
            st_kept.append(g)
    gainers = st_kept
    if st_excluded:
        print(f"ST excluded at screen: {st_excluded} "
              f"[{time.time() - t0:.0f}s]")

    stages = {"gainers_3_9.9": len(gainers), "bj_excluded": bj_excluded,
              "st_excluded": st_excluded,
              "pass_ab": 0, "no_daily_data": 0, "prefetch_capped": 0,
              "minute_failed": 0, "validated": 0, "no_1430_bar": 0,
              "fail_ma5": 0, "fail_gain1430": 0}

    # Yesterday's close comes free from Sina (`settlement`); only the
    # day-before close needs daily data. Prefetch it serially for
    # codes missing it in cache (threaded akshare daily fetches
    # segfault on this machine -- verified 2026-12-07; serial with a
    # 240s cap keeps the 14:40 target safe). Fetch range ends at
    # yesterday so no partial today-bar poisons the cache.
    capped_codes = set()
    if live_closes:
        # Fetch highest-gain codes first so the cap, if hit, bites the
        # lowest gains (least likely to reach the top 10). Nightly
        # warm_daily_cache.py normally makes `need` empty.
        pct_of = {g["code"]: g.get("changepercent") or 0 for g in gainers}
        need = sorted(
            (g["code"] for g in gainers if prev2 not in hc.load_daily(g["code"])),
            key=lambda c: -pct_of.get(c, 0))
        fetched = 0
        for i, code in enumerate(need):
            if time.time() - t0 > PREFETCH_CAP_S:
                capped_codes = set(need[i:])
                print(f"Prefetch cap hit at {fetched}/{len(need)} codes "
                      f"[{time.time() - t0:.0f}s]; rest -> prefetch_capped")
                break
            hc.fetch_daily_rows(code, prev2, prev)
            fetched += 1
        if need:
            print(f"Prefetched day-before closes for {fetched}/{len(need)} codes "
                  f"[{time.time() - t0:.0f}s]")

    candidates = []
    for g in gainers:
        code, settle, trade = g["code"], g["settlement"], g["trade"]
        fe = funnel[code]
        if trade <= settle:
            fe.update(stage="ab", outcome="rejected", reason="not_up_today",
                      prev_close=settle,
                      detail=f"trade {trade} <= yesterday close {settle}")
            continue
        if live_closes:
            cached = hc.load_daily(code)
            c_prev = settle
            cached_prev = (cached.get(prev) or {}).get("close")
            if cached_prev is not None and abs(cached_prev - settle) > 0.011:
                print(f"CLOSE-WARN {code}: settlement {settle} != cached "
                      f"{prev} close {cached_prev}; using cached")
                c_prev = cached_prev
            c_prev2 = (cached.get(prev2) or {}).get("close")
        else:
            c_prev, c_prev2 = close_fn(code, prev, prev2)
        if c_prev is None or c_prev2 is None or c_prev <= 0 or c_prev2 <= 0:
            if code in capped_codes:
                stages["prefetch_capped"] += 1
                fe.update(stage="ab", outcome="rejected",
                          reason="prefetch_capped",
                          detail=f"day-before close not fetched: {PREFETCH_CAP_S}s "
                                 f"prefetch cap hit (not a data outage)")
            else:
                stages["no_daily_data"] += 1
                fe.update(stage="ab", outcome="rejected", reason="no_daily_data",
                          detail=f"daily closes missing for {prev}/{prev2}")
            continue
        if c_prev > c_prev2:
            fe.update(stage="ab", outcome="rejected", reason="not_first_day_up",
                      prev_close=c_prev,
                      detail=f"yesterday {c_prev} > day-before {c_prev2}")
            continue
        fe.update(stage="minute", outcome="pending", prev_close=c_prev)
        candidates.append({**g, "is_st": g.get("is_st", "ST" in g["name"].upper()),
                           "prev_close": c_prev, "prev2_close": c_prev2})
    stages["pass_ab"] = len(candidates)
    print(f"First-day-up pass: {len(candidates)} [{time.time() - t0:.0f}s]")

    # Minute bars: parallel first pass (4 threads, like screen_live),
    # then 60s-spaced retries for codes still missing the 14:30 bar.
    minute_bars = {}
    minute_errors = {}

    def _fetch_minute(code, refresh=False):
        try:
            return code, minute_fn(code, today, datestr, refresh=refresh), None
        except Exception as e:  # noqa: BLE001
            return code, None, e

    if candidates:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=4) as ex:
            for code, bars, err in ex.map(_fetch_minute,
                                          [c["code"] for c in candidates]):
                if err is not None:
                    minute_errors[code] = err
                else:
                    minute_bars[code] = bars
        for attempt in range(2):
            missing = [c["code"] for c in candidates
                       if c["code"] not in minute_errors
                       and f"{today} 14:30:00" not in minute_bars.get(c["code"], {})]
            if not missing:
                break
            print(f"Minute retry {attempt + 1}: {len(missing)} codes missing "
                  f"14:30 bar; waiting 60s [{time.time() - t0:.0f}s]")
            sleep_fn(60)
            with ThreadPoolExecutor(max_workers=4) as ex:
                for code, bars, err in ex.map(
                        lambda cd: _fetch_minute(cd, refresh=True), missing):
                    if err is not None:
                        minute_errors[code] = err
                    else:
                        minute_bars[code] = bars
    print(f"Minute bars ready for {len(minute_bars)} codes "
          f"[{time.time() - t0:.0f}s]")

    validated = []
    for c in candidates:
        code = c["code"]
        fe = funnel[code]
        if code in minute_errors:
            stages["minute_failed"] += 1
            fe.update(stage="minute", outcome="rejected", reason="minute_failed",
                      detail=str(minute_errors[code])[:120])
            continue
        bars = minute_bars.get(code, {})
        day = sorted((ts, v) for ts, v in bars.items() if ts.startswith(today))
        idx = next((i for i, (ts, _) in enumerate(day)
                    if ts == f"{today} 14:30:00"), None)
        if idx is None or idx < 5:
            stages["no_1430_bar"] += 1
            fe.update(stage="minute", outcome="rejected", reason="no_1430_bar",
                      detail=f"14:30 bar missing or <6 bars through it "
                             f"(have {len(day)} bars today)")
            continue
        closes = [v for _, v in day[: idx + 1]]
        ma_now = sum(closes[-5:]) / 5
        ma_prev = sum(closes[-6:-1]) / 5
        close_1430 = closes[-1]
        gain1430 = close_1430 / c["prev_close"] - 1
        fe["gain_1430"] = round(gain1430, 4)
        if not (ma_now > ma_prev and close_1430 > ma_now):
            stages["fail_ma5"] += 1
            fe.update(stage="minute", outcome="rejected", reason="fail_ma5",
                      detail=f"MA5 {ma_now:.3f} vs prev bar {ma_prev:.3f}, "
                             f"close1430 {close_1430}")
            continue
        if not (0.03 <= gain1430 <= 0.099):
            stages["fail_gain1430"] += 1
            fe.update(stage="minute", outcome="rejected", reason="fail_gain1430",
                      detail=f"gain1430 {gain1430 * 100:.2f}% outside [3, 9.9]")
            continue
        fe.update(stage="validated", outcome="pending")
        validated.append({**c, "gain1430": gain1430, "ma5_1430": ma_now,
                          "close_1430": close_1430})
    stages["validated"] = len(validated)
    validated.sort(key=lambda x: (-x["gain1430"], x["code"]))
    top10 = validated[:10]
    for rank, c in enumerate(validated, 1):
        fe = funnel[c["code"]]
        fe["rank"] = rank
        # Record the tie-break basis when the recorded (4dp) 14:30 gain
        # ties a neighbour, so a tied rank can be audited later.
        tied = [o["code"] for o in validated
                if o is not c and round(o["gain1430"], 4) == round(c["gain1430"], 4)]
        if tied:
            fe["tie_break"] = {
                "basis": "full-precision gain1430 desc, then code asc",
                "gain1430_full": c["gain1430"], "tied_with": tied}
        if rank <= 10:
            fe.update(outcome="selected", reason=None)
        else:
            fe.update(outcome="rejected", reason="ranked_below_top10")
    print(f"Validated: {len(validated)}; top10: "
          f"{[(c['code'], round(c['gain1430'] * 100, 2)) for c in top10]} "
          f"[{time.time() - t0:.0f}s]")

    def top_entry(c):
        return {"code": c["code"], "name": c["name"], "market": c["market"],
                "gain_close": round(c["trade"] / c["prev_close"] - 1, 4),
                "gain_1430": round(c["gain1430"], 4),
                "buy_price_1430": c["close_1430"], "is_st": c["is_st"],
                "close": c["trade"], "prev_close": c["prev_close"],
                "ma5_1430": round(c["ma5_1430"], 3)}

    doc = {
        "date": today,
        "prev_date": prev,
        "prev2_date": prev2,
        "screened_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "intraday_1431",
        "rule": RULE,
        "coverage_note": BJ_COVERAGE_NOTE,
        "stages": stages,
        "top10": [top_entry(c) for c in top10],
        "validated": [top_entry(c) for c in validated],
        "funnel": list(funnel.values()),
    }
    return doc


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    today = args.date or datetime.now(CST).date().isoformat()
    hc.install_run_log("screen", today.replace("-", ""), today, "intraday")
    doc = run_screen(today)
    if doc is None:
        return 0
    out = os.path.join(BASE, f"screen_{today.replace('-', '')}.json")
    hc.save_json(out, doc)
    print(f"Wrote {out} (top10={len(doc['top10'])}, stages={doc['stages']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
