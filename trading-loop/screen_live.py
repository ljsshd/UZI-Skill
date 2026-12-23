#!/usr/bin/env python3
"""Evening screener for the new daily loop (Douyin rule, live data).

Usage:
  python3 ~/workspace/uzi-swing-top10/screen_live.py [YYYY-MM-DD]

Runs at 15:05 after close (Mon-Fri). Screens the day's gainers with the
same mechanical rule as the backtest (backtest_overnight.py):
  (a) today's gain in [+3%, +9.9%] (spot 涨跌幅, after close = final);
  (b) "first day up": today close > yesterday close AND yesterday close
      <= day-before close;
  (c) 10-min MA5 turning up at the 14:30 bar AND the 14:30 bar's close
      > MA5 AND the 14:30 gain in [+3%, +9.9%].
Ranks validated candidates by 14:30 gain, takes the top 10.

Data:
  - gainers + today close: Sina market-center API
    (vip.stock.finance.sina.com.cn .../Market_Center.getHQNodeData, paged
    by changepercent desc). stock_zh_a_spot_em is NOT used -- it goes
    through push2, which rate-limits this egress IP.
    Known gap: the Sina endpoint returns [] for every Beijing node name
    tried (bj_a/bj/bjs), so BJ stocks are NOT screened (HS A only, ~95%
    of the market). Recorded in the screen file as coverage_note.
  - yesterday / day-before closes: backtest daily cache
    (~/workspace/uzi-swing-top10/backtest_cache/daily/), with a serial
    on-demand fetch for codes missing from the cache.
  - 10-min bars: akshare stock_zh_a_minute(period='10'), fetched FRESH
    (never the backtest's minute cache -- it was pulled before 14:30 and
    lacks today's 14:30 bar); cached per day under
    backtest_cache/minute_live/<YYYYMMDD>/ for reruns.
Writes screen_YYYYMMDD.json in ~/workspace/uzi-swing-top10/ and prints
a stage summary. Prints NON_TRADING_DAY and exits 0 on non-trading days.
Never places orders. Never touches the UZI repo.
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

BASE = Path("/home/hatch/workspace/uzi-swing-top10")
sys.path.insert(0, str(BASE))
import backtest_overnight as bo  # reuse pacing / retry / prefix / json helpers

CST = timezone(timedelta(hours=8))
MINUTE_LIVE_DIR = bo.CACHE / "minute_live"
LOG_DIR = (Path.home() / "workspace/goals/gametrader-simulated-a-share-trading"
           / "hidden_files/logs")


class _Tee:
    """Duplicate stdout to the run log (留痕); console output unchanged."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            try:
                st.write(s)
            except Exception:  # noqa: BLE001
                pass
        return len(s)

    def flush(self):
        for st in self.streams:
            try:
                st.flush()
            except Exception:  # noqa: BLE001
                pass

    def isatty(self):
        return False


def install_run_log(datestr, today):
    """Append this run's stdout to hidden_files/logs/screen_<datestr>.log.
    Logging must never break screening: any failure leaves stdout alone."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        f = open(LOG_DIR / f"screen_{datestr}.log", "a", encoding="utf-8")
        f.write(f"\n=== screen_live run {datetime.now(CST).strftime('%Y-%m-%d %H:%M:%S')} "
                f"CST date={today} ===\n")
        f.flush()
        sys.stdout = _Tee(sys.stdout, f)
    except Exception:  # noqa: BLE001
        pass


def log(*a):
    print(f"[{time.strftime('%H:%M:%S')}]", *a, flush=True)


def market_of(code: str) -> str:
    if code.startswith(("60", "68")):
        return "SH"
    if code.startswith(("00", "30")):
        return "SZ"
    return "BJ"


def daily_closes(code: str, d1: str, d2: str):
    """(yesterday close, day-before close) from the backtest daily cache;
    serial on-demand fetch if the code is missing from the cache."""
    data = bo.load_json(bo.DAILY_DIR / f"{code}.json")
    if data:
        by_date = {r["date"]: r for r in data["rows"]}
        r1, r2 = by_date.get(d1), by_date.get(d2)
        if r1 and r2:
            return r1["close"], r2["close"]
    # missing from cache: fetch the last few days serially (MiniRacer is
    # only unsafe under concurrency; serial calls in one process are fine)
    import akshare as ak

    try:
        df = bo.fetch_with_retry(
            lambda: ak.stock_zh_a_daily(
                symbol=bo.prefix(code), start_date=d2.replace("-", ""),
                end_date=d1.replace("-", ""), adjust="",
            ),
            f"sina-daily-live-{code}",
        )
    except Exception as e:  # noqa: BLE001
        log(f"{code} 日线补拉失败: {str(e)[:80]}")
        return None, None
    if df is None or len(df) == 0:
        return None, None
    by_date = {str(r["date"]): float(r["close"]) for _, r in df.iterrows()}
    return by_date.get(d1), by_date.get(d2)


def fetch_minute_live(code: str, datestr: str):
    """Fresh 10-min bars for one code; per-day cache for reruns."""
    import akshare as ak

    day_dir = MINUTE_LIVE_DIR / datestr
    path = day_dir / f"{code}.json"
    cached = bo.load_json(path)
    if cached:
        return code, cached
    try:
        df = bo.fetch_with_retry(
            lambda: ak.stock_zh_a_minute(symbol=bo.prefix(code), period="10"),
            f"minute-live-{code}",
        )
    except bo.AbortRun:
        raise
    except Exception as e:  # noqa: BLE001
        log(f"{code} 10分钟线失败: {str(e)[:80]}")
        return code, None
    if df is None or len(df) == 0:
        return code, None
    rows = []
    for _, r in df.iterrows():
        try:
            rows.append({
                "day": str(r["day"]),
                "open": float(r["open"]),
                "close": float(r["close"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
            })
        except (ValueError, TypeError):
            continue
    doc = {"code": code, "rows": rows}
    bo.save_json(path, doc)
    return code, doc


def fetch_gainers_sina():
    """Gainers list from the Sina market-center API (no push2 dependency --
    stock_zh_a_spot_em goes through push2, which rate-limits this egress IP).
    Pages changepercent desc until it drops below 3%; keeps 3.0-9.9% only.
    node hs_a = Shanghai+Shenzhen A; bj_a = Beijing A (best effort).
    Returns (gainers, band_rejects): band_rejects records stocks seen on
    the paged list but dropped by the 3-9.9% band (pct > 9.9 limit-up
    zone, or in-band pct whose trade/settlement gain falls outside
    [3%, 9.9%]) so the funnel trace can show why they never entered."""
    import requests

    UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
    url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/"
           "json_v2.php/Market_Center.getHQNodeData")
    out = []
    band_rejects = []
    seen = set()
    for node in ("hs_a", "bj_a"):
        page = 1
        while page <= 25:
            params = {"page": page, "num": 100, "sort": "changepercent", "asc": 0,
                      "node": node, "symbol": "", "_solt": 2}
            try:
                r = requests.get(url, params=params, timeout=30, headers=UA)
                data = r.json()
            except Exception as e:  # noqa: BLE001
                log(f"Sina 涨幅榜 {node} 第 {page} 页失败: {str(e)[:80]}")
                break
            if not isinstance(data, list) or not data:
                log(f"Sina 涨幅榜 {node}: 第 {page} 页无数据, 停止")
                break
            last_pct = None
            for item in data:
                try:
                    pct = float(item["changepercent"])
                    last_pct = pct
                    code = str(item["code"]).zfill(6)
                    if code in seen:
                        continue
                    trade = float(item["trade"])
                    settle = float(item["settlement"])
                    if trade <= 0 or settle <= 0:
                        continue
                    gain = trade / settle - 1
                    if not (3.0 <= pct <= 9.9) or not (0.03 <= gain <= 0.099):
                        # band reject: record for the funnel trace, but only
                        # the gainers band itself (pct > 9.9 limit-up zone,
                        # or in-band pct with out-of-band trade/settlement
                        # gain); sub-3% rows are the rest of the market.
                        if pct > 9.9 or (3.0 <= pct <= 9.9):
                            seen.add(code)
                            band_rejects.append({
                                "code": code, "name": str(item["name"]),
                                "close": trade, "gain_close": round(gain, 4),
                                "is_st": "ST" in str(item["name"])})
                        continue
                    seen.add(code)
                    out.append({"code": code, "name": str(item["name"]),
                                "close": trade, "gain_close": round(gain, 4),
                                "is_st": "ST" in str(item["name"])})
                except (KeyError, ValueError, TypeError):
                    continue
            if last_pct is None or last_pct < 3.0:
                break
            page += 1
            time.sleep(0.5)
        log(f"Sina 涨幅榜 {node}: 翻到第 {page} 页")
    return out, band_rejects


def funnel_entry(g, stage, outcome, reason=None, rank=None, gain_1430=None,
                 prev_close=None):
    """One screening-funnel trace record (留痕): how far a stock got and
    why it stopped. Additive only -- never feeds back into decisions."""
    return {"code": g["code"], "name": g["name"], "market": market_of(g["code"]),
            "is_st": g["is_st"], "stage": stage, "outcome": outcome,
            "reason": reason, "rank": rank,
            "gain_close": g.get("gain_close"), "gain_1430": gain_1430,
            "close": g.get("close"), "prev_close": prev_close}


def main():
    today = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    d = date.fromisoformat(today)
    datestr = d.strftime("%Y%m%d")
    install_run_log(datestr, today)

    cal = bo.load_json(bo.CAL_FILE)
    if not cal:
        cal = bo.stage_calendar()
    days = cal["days"]
    if today not in days:
        print(f"NON_TRADING_DAY {today}")
        return 0
    i = days.index(today)
    if i < 2:
        print(f"NO_HISTORY {today}: not enough prior trading days")
        return 1
    d1, d2 = days[i - 1], days[i - 2]
    log(f"筛选 {today}: 昨日 {d1}, 前日 {d2}")

    gainers, band_rejects = fetch_gainers_sina()
    # Funnel trace (留痕): one record per stock that entered the funnel,
    # keyed by code, updated as it moves through the stages. Band rejects
    # stopped before the gainers stage; gainers start at stage "ab".
    funnel = {}
    for g in band_rejects:
        funnel[g["code"]] = funnel_entry(g, "band", "rejected", "gain_out_of_band")
    for g in gainers:
        funnel[g["code"]] = funnel_entry(g, "ab", "pending")
    if not gainers:
        print("FATAL: Sina 涨幅榜为空, abort (do not screen on stale data)")
        return 1
    log(f"涨幅 3-9.9% 的票: {len(gainers)} 只 (涨幅带外记录 {len(band_rejects)} 只)")
    if not gainers:
        doc = {"date": today, "screened_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
               "stages": {"gainers_3_9.9": 0, "pass_ab": 0, "validated": 0},
               "top10": [], "validated": [], "funnel": list(funnel.values())}
        bo.save_json(BASE / f"screen_{datestr}.json", doc)
        print("DONE gainers=0 validated=0 top10=0")
        return 0

    # (b) first day up, using cached daily closes
    pass_ab = []
    n_no_daily = 0
    for g in gainers:
        c1, c2 = daily_closes(g["code"], d1, d2)
        if c1 is None or c2 is None or c1 <= 0 or c2 <= 0:
            n_no_daily += 1
            funnel[g["code"]].update(stage="ab", outcome="rejected",
                                     reason="no_daily_data")
            continue
        if not (g["close"] > c1 and c1 <= c2):
            funnel[g["code"]].update(stage="ab", outcome="rejected",
                                     reason="not_first_day_up", prev_close=c1)
            continue
        funnel[g["code"]].update(stage="minute", outcome="pending", prev_close=c1)
        pass_ab.append({**g, "prev_close": c1})
    log(f"(a)(b) 通过: {len(pass_ab)} 个; 无日线 {n_no_daily} 只")

    # (c) 10-min MA5 at the 14:30 bar, fresh minute data
    need = sorted({x["code"] for x in pass_ab})
    log(f"10分钟阶段: 需拉 {len(need)} 只票 (4 线程)")
    minutes = {}
    failed_m = []
    done_m = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(fetch_minute_live, c, datestr): c for c in need}
        for fut in as_completed(futs):
            code, doc = fut.result()
            done_m += 1
            if doc is None:
                failed_m.append(code)
            else:
                minutes[code] = doc
            if done_m % 50 == 0:
                log(f"10分钟进度 {done_m}/{len(need)}, 失败 {len(failed_m)}")
    log(f"10分钟拉取完成: 失败 {len(failed_m)} 只: {failed_m[:20]}")

    validated = []
    no_bar = fail_c = fail_gain = 0
    for x in pass_ab:
        fe = funnel[x["code"]]
        mdata = minutes.get(x["code"])
        if not mdata:
            fe.update(stage="minute", outcome="rejected", reason="minute_failed")
            continue
        bars = sorted(mdata["rows"], key=lambda b: b["day"])
        idx = None
        for j, b in enumerate(bars):
            if b["day"] == f"{today} 14:30:00":
                idx = j
                break
        if idx is None or idx < 5:
            no_bar += 1
            fe.update(stage="minute", outcome="rejected", reason="no_1430_bar")
            continue
        closes = [b["close"] for b in bars[: idx + 1]]
        if len(closes) < 6:
            no_bar += 1
            fe.update(stage="minute", outcome="rejected", reason="no_1430_bar")
            continue
        ma_now = sum(closes[-5:]) / 5
        ma_prev = sum(closes[-6:-1]) / 5
        close_1430 = closes[-1]
        # gain1430 computed here for the funnel trace; the two decision
        # checks below are unchanged (MA first, then the gain band).
        gain1430 = close_1430 / x["prev_close"] - 1
        fe["gain_1430"] = round(gain1430, 4)
        if not (ma_now > ma_prev and close_1430 > ma_now):
            fail_c += 1
            fe.update(stage="minute", outcome="rejected", reason="fail_ma5")
            continue
        if not (0.03 <= gain1430 <= 0.099):
            fail_gain += 1
            fe.update(stage="minute", outcome="rejected", reason="fail_gain1430")
            continue
        fe.update(stage="validated", outcome="pending")
        validated.append({
            "code": x["code"], "name": x["name"], "market": market_of(x["code"]),
            "gain_close": x["gain_close"], "gain_1430": round(gain1430, 4),
            "buy_price_1430": close_1430, "is_st": x["is_st"],
        })
    validated.sort(key=lambda v: -v["gain_1430"])
    top10 = validated[:10]
    for rank, v in enumerate(validated, 1):
        fe = funnel[v["code"]]
        fe["rank"] = rank
        if rank <= 10:
            fe.update(outcome="selected", reason=None)
        else:
            fe.update(outcome="rejected", reason="ranked_below_top10")
    log(f"验证完成: 通过 {len(validated)} 个; 无 14:30 Bar {no_bar}; "
        f"MA5 未拐头 {fail_c}; 14:30 涨幅不在区间 {fail_gain}")
    log(f"漏斗留痕: 共 {len(funnel)} 只 (涨幅带外 {len(band_rejects)} + "
        f"涨幅榜 {len(gainers)}), 选中 {len(top10)} 只")

    doc = {
        "date": today,
        "screened_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "rule": "first-day-up + gain 3-9.9% + 10-min MA5 up at 14:30 + 14:30 gain 3-9.9%",
        "coverage_note": "Sina endpoint returns [] for Beijing nodes; HS A only (BJ not screened)",
        "stages": {
            "gainers_3_9.9": len(gainers),
            "pass_ab": len(pass_ab),
            "no_daily_data": n_no_daily,
            "minute_failed": len(failed_m),
            "validated": len(validated),
            "no_1430_bar": no_bar,
            "fail_ma5": fail_c,
            "fail_gain1430": fail_gain,
        },
        "top10": top10,
        "validated": validated,
        "funnel": list(funnel.values()),
    }
    bo.save_json(BASE / f"screen_{datestr}.json", doc)
    for t in top10:
        log(f"TOP10 {t['code']} {t['name']} 14:30 涨幅 {t['gain_1430']*100:.2f}% "
            f"收盘涨幅 {t['gain_close']*100:.2f}% 14:30 价 {t['buy_price_1430']}"
            + (" ST" if t["is_st"] else ""))
    print(f"DONE gainers={len(gainers)} pass_ab={len(pass_ab)} "
          f"validated={len(validated)} top10={len(top10)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
