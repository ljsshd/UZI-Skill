"""Shared helpers for the hybrid trading loop (2026-12-07).

Hybrid loop: 14:30 intraday screen -> UZI on top 10 -> buy >65
qualifiers same afternoon (14:53-14:58) -> sell next trading day
(Day 1) via per-stock UZI-derived stop/target + 14:50 close-exit
sweep (monitor 14:55 backstop). Replaces the swing loop.

This module holds: paths/constants, run-log tee, calendar helpers,
daily-bar cache/fetch, Tencent quotes, UZI cache extraction
(score/coverage/votes/MA levels/battle_plan/data_gaps/source_stats),
per-stock stop/target computation, and the levels/exit stores shared
by the afternoon driver, the monitors, and the review.

Levels (Taro-approved 2026-12-07, from UZI per-stock analysis):
  STOP   = UZI MA10 if present and < panel price; else MA20 if <
           panel price; else battle_plan stop.
  TARGET = prior-20-day high (20 trading days before today) capped
           at battle_plan target; battle_plan target when no overhead
           resistance (prior-20H <= panel price) or data missing.
Levels are absolute prices fixed at scoring time (never rescaled to
fill). A buy whose quote/fill is outside [stop, target] is skipped.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from datetime import date, datetime, timezone, timedelta

HOME = os.path.expanduser("~")
TOP10_DIR = os.environ.get("HYBRID_TOP10_DIR", os.path.join(HOME, "workspace/uzi-swing-top10"))
UZI_DIR = os.path.join(HOME, "workspace/uzi-skill")
CACHE_DIR = os.environ.get("HYBRID_CACHE_DIR", os.path.join(
    UZI_DIR, "skills/deep-analysis/scripts/.cache"))
REPO_LIB = os.path.join(UZI_DIR, "skills/deep-analysis/scripts")
VENV_PY = os.path.join(HOME, "workspace/uzi-venv/bin/python")
OUT_DIR = os.environ.get("HYBRID_OUT_DIR", os.path.join(
    HOME, "workspace/goals/gametrader-simulated-a-share-trading/hidden_files"))
DAILY_DIR = os.path.join(TOP10_DIR, "backtest_cache/daily")
CAL_FILE = os.path.join(TOP10_DIR, "backtest_cache/calendar.json")
CST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}

MIN_SCORE = 65
MIN_COVERAGE = 85.0
EXCLUDE_ST = True
MAX_HOLDINGS = 3
MX_CAP = 20000.0
TARGET_FLOOR_PCT = 0.05  # target >= scoring price x 1.05 (Friday decision item 2A)

# Afternoon timeline (CST). Buys only for stocks scored by BUY_CUTOFF.
SCREEN_AT = (14, 31)
SWEEP_AT = (14, 50)
BUY_START = (14, 53)
BUY_CUTOFF = (14, 53)   # scored_at must be <= 14:53 to be buyable
BUY_END = (14, 58)      # all buy orders placed by 14:58
CLOSE_EXIT_BACKSTOP = (14, 55)


# ---------------------------------------------------------------------------
# Run-log tee (留痕): duplicate stdout to OUT_DIR/logs/<prefix>_<datestr>.log
# ---------------------------------------------------------------------------

class _Tee:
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


def install_run_log(prefix, datestr, today, mode=""):
    """Append this run's stdout to OUT_DIR/logs/<prefix>_<datestr>.log.
    Logging must never break trading: any failure leaves stdout alone."""
    try:
        log_dir = os.path.join(OUT_DIR, "logs")
        os.makedirs(log_dir, exist_ok=True)
        f = open(os.path.join(log_dir, f"{prefix}_{datestr}.log"), "a", encoding="utf-8")
        f.write(f"\n=== {prefix} run {datetime.now(CST).strftime('%Y-%m-%d %H:%M:%S')} "
                f"CST date={today} mode={mode} ===\n")
        f.flush()
        sys.stdout = _Tee(sys.stdout, f)
    except Exception:  # noqa: BLE001
        pass


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def market_of(code6: str) -> str:
    if code6.startswith(("60", "68")):
        return "SH"
    if code6.startswith(("00", "30")):
        return "SZ"
    return "BJ"


def symbol_of(code6: str) -> str:
    return f"{code6}.{market_of(code6)}"


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------

def load_calendar():
    cal = load_json(CAL_FILE, {}) or {}
    return cal.get("days", []) or []


def is_trading_day(today, days):
    if days and today <= days[-1]:
        return today in days
    return date.fromisoformat(today).weekday() < 5


def prev_trading_day(today, days):
    if today in days:
        i = days.index(today)
        if i >= 1:
            return days[i - 1]
    d = date.fromisoformat(today) - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


def next_trading_day(today, days):
    if today in days:
        i = days.index(today)
        if i + 1 < len(days):
            return days[i + 1]
    d = date.fromisoformat(today) + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.isoformat()


def trading_days_before(today, days, n):
    """The n trading days strictly before `today`, ascending."""
    prior = [d for d in days if d < today]
    return prior[-n:] if prior else []


# ---------------------------------------------------------------------------
# Daily bars: backtest cache (ends 2026-12-03) + akshare fetch fallback
# that appends fetched rows back into the cache files.
# ---------------------------------------------------------------------------

def _prefix(code6: str) -> str:
    # BJ: 43/83/87/88xxxx and 920xxx (new BJ codes); SH B-shares are
    # 900xxx only -- check 920 before the generic "9" -> SH rule.
    if code6.startswith("920") or code6.startswith(("4", "8")):
        return "bj" + code6
    if code6.startswith(("6", "9")):
        return "sh" + code6
    return "sz" + code6


def load_daily(code6):
    """{date: {date,open,high,low,close}} from the daily cache file."""
    data = load_json(os.path.join(DAILY_DIR, f"{code6}.json"))
    if not data:
        return {}
    return {r["date"]: r for r in data.get("rows", [])}


def fetch_daily_rows(code6, start, end):
    """Fetch daily bars [start, end] via akshare (Sina), append/merge
    into the cache file, return {date: row}. Serial calls only.
    Returns {} on failure (never raises)."""
    try:
        import akshare as ak
    except Exception:
        return {}
    try:
        df = ak.stock_zh_a_daily(
            symbol=_prefix(code6),
            start_date=start.replace("-", ""), end_date=end.replace("-", ""),
            adjust="")
    except Exception as e:  # noqa: BLE001
        print(f"DAILY-FETCH-WARN {code6}: {str(e)[:100]}")
        return {}
    if df is None or len(df) == 0:
        return {}
    rows = {}
    for _, r in df.iterrows():
        try:
            dstr = str(r["date"])[:10]
            rows[dstr] = {"date": dstr, "open": float(r["open"]),
                          "high": float(r["high"]), "low": float(r["low"]),
                          "close": float(r["close"])}
        except (KeyError, ValueError, TypeError):
            continue
    if rows:
        os.makedirs(DAILY_DIR, exist_ok=True)
        path = os.path.join(DAILY_DIR, f"{code6}.json")
        data = load_json(path) or {"code": code6, "src": "sina-live", "rows": []}
        by = {r["date"]: r for r in data.get("rows", [])}
        by.update(rows)
        data["rows"] = [by[d] for d in sorted(by)]
        save_json(path, data)
    return rows


def daily_bars(code6, start, end, fetch=True):
    """{date: row} for [start, end]: cache first, fetch the missing
    tail (cache ends 2026-12-03) and merge."""
    bars = {d: r for d, r in load_daily(code6).items() if start <= d <= end}
    if fetch:
        cached = load_daily(code6)
        last = max(cached) if cached else None
        if last is None or last < end:
            fetch_start = start if last is None else max(start, last)
            fetched = fetch_daily_rows(code6, fetch_start, end)
            for d, r in fetched.items():
                if start <= d <= end:
                    bars[d] = r
    return bars


def daily_closes(code6, d1, d2):
    """(close on d1, close on d2) with fetch fallback; (None, None)
    when unavailable. Mirrors screen_live.daily_closes but refreshes
    the cache for post-2026-12-03 dates."""
    bars = load_daily(code6)
    r1, r2 = bars.get(d1), bars.get(d2)
    if r1 and r2:
        return r1["close"], r2["close"]
    fetched = fetch_daily_rows(code6, d2, d1)
    bars.update(fetched)
    r1, r2 = bars.get(d1), bars.get(d2)
    if r1 and r2:
        return r1["close"], r2["close"]
    return None, None


def prior_20d_high(code6, today, days, candles=None):
    """Highest high of the 20 trading days before `today`.
    Primary: UZI candles_60d (rows with date < today). Fallback:
    daily cache/fetch. Returns (value_or_None, source)."""
    want = trading_days_before(today, days, 20)
    if candles:
        by = {str(c.get("date"))[:10]: c for c in candles
              if isinstance(c, dict) and c.get("date")}
        highs = [float(by[d]["high"]) for d in want
                 if d in by and by[d].get("high") is not None]
        if len(highs) >= 15:  # tolerate a few missing candles
            return max(highs), "uzi_candles_60d"
    if want:
        bars = daily_bars(code6, want[0], want[-1])
        highs = [bars[d]["high"] for d in want if d in bars]
        if highs:
            return max(highs), "daily_bars"
    return None, "missing"


# ---------------------------------------------------------------------------
# Tencent quotes
# ---------------------------------------------------------------------------

def tencent_quotes(symbols):
    """Batch Tencent quotes. Returns {code6: (current, open, prev_close)}.
    HYBRID_QUOTES_FIXTURE (JSON {code6: [cur, open, prev]}) overrides."""
    fx_path = os.environ.get("HYBRID_QUOTES_FIXTURE")
    if fx_path:
        fx = load_json(fx_path, {}) or {}
        return {k: tuple(v) for k, v in fx.items()}
    import requests

    out = {}
    prefixed = []
    for s in symbols:
        code = s.split(".")[0]
        mkt = s.split(".")[1] if "." in s else "SZ"
        prefixed.append(("sh" if mkt == "SH" else "bj" if mkt == "BJ" else "sz") + code)
    try:
        r = requests.get("https://qt.gtimg.cn/q=" + ",".join(prefixed),
                         timeout=45, headers=UA)
        for chunk in r.text.strip().split(";"):
            chunk = chunk.strip()
            if not chunk or "=" not in chunk:
                continue
            f = chunk.split("=", 1)[1].strip().strip('"').split("~")
            if len(f) < 6:
                continue
            try:
                code = f[2]
                cur = float(f[3])
                prev = float(f[4])
                opn = float(f[5]) if f[5] else None
                if cur > 0:
                    out[code] = (cur, opn, prev)
            except ValueError:
                continue
    except Exception as e:  # noqa: BLE001
        print(f"TENCENT-WARN quote fetch failed: {e}")
    return out


# ---------------------------------------------------------------------------
# UZI cache extraction
# ---------------------------------------------------------------------------

def parse_yuan(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return round(float(s), 2)
    try:
        return round(float(str(s).replace("¥", "").replace(",", "").strip()), 2)
    except (ValueError, TypeError):
        return None


def _extract_data_gaps(cache_dir, raw):
    gaps = load_json(os.path.join(cache_dir, "_data_gaps.json"), {})
    tasks = gaps.get("tasks") if isinstance(gaps, dict) else None
    if isinstance(tasks, list) and tasks:
        return sorted({t["dim"] for t in tasks
                       if isinstance(t, dict) and t.get("dim")})
    ig = (raw.get("_integrity", {}) or {}) if raw else {}
    dims = set()
    for key in ("missing_critical", "missing_optional", "missing_enrichment"):
        for item in ig.get(key) or []:
            if isinstance(item, dict) and item.get("dim"):
                dims.add(item["dim"])
    return sorted(dims)


def _extract_source_stats(stats_doc, ticker, today):
    runs = (stats_doc.get("runs") or []) if isinstance(stats_doc, dict) else []
    best = None
    for r in runs:
        if not isinstance(r, dict) or r.get("ticker") != ticker:
            continue
        fin = str(r.get("finished_at") or "")
        if fin[:10] != today:
            continue
        if best is None or fin >= str(best.get("finished_at") or ""):
            best = r
    if best is None:
        return None
    lanes = {}
    for lane, v in (best.get("lanes") or {}).items():
        if not isinstance(v, dict):
            continue
        lanes[lane] = {"calls": v.get("calls"), "ok": v.get("success"),
                       "fail": v.get("failure"), "tripped": bool(v.get("tripped"))}
    return {"finished_at": best.get("finished_at"), "lanes": lanes}


def extract_votes(panel):
    """Per-voter detail from panel.json investors[] (留痕 for Friday
    calibration): id, name, signal, score, confidence, verdict,
    abstention/skip reason, headline. Plus bulls/bears counts."""
    votes = []
    bulls = bears = 0
    for inv in (panel or {}).get("investors", []) or []:
        if not isinstance(inv, dict):
            continue
        sig = str(inv.get("signal", "")).lower()
        if "bull" in sig:
            bulls += 1
        elif "bear" in sig:
            bears += 1
        votes.append({
            "investor_id": inv.get("investor_id"),
            "name": inv.get("name"),
            "signal": inv.get("signal"),
            "score": inv.get("score"),
            "confidence": inv.get("confidence"),
            "verdict": inv.get("verdict"),
            "abstention_category": inv.get("abstention_category"),
            "skip_reason": inv.get("skip_reason"),
            "headline": inv.get("headline"),
        })
    sd = (panel or {}).get("signal_distribution") or {}
    if isinstance(sd, dict) and sd:
        bulls = int(sd.get("bullish", bulls) or 0)
        bears = int(sd.get("bearish", bears) or 0)
    return votes, bulls, bears


def extract_uzi(code, market, today, cache_root=None):
    """Extract one stock's UZI results from the panel cache.
    Returns a dict (score None when the panel produced nothing)."""
    cache_root = cache_root or CACHE_DIR
    ticker = f"{code}.{market}"
    cache = os.path.join(cache_root, ticker)
    synth = load_json(os.path.join(cache, "synthesis.json"), {}) or {}
    panel = load_json(os.path.join(cache, "panel.json"), {}) or {}
    raw = load_json(os.path.join(cache, "raw_data.json"), {}) or {}
    stats_doc = load_json(os.path.join(cache_root, "_global", "source_stats.json"), {}) or {}

    score = synth.get("overall_score")
    coverage = (raw.get("_integrity", {}) or {}).get("coverage_pct")
    bz = synth.get("buy_zones", {}) or {}
    panel_price = (bz.get("youzi") or {}).get("price")
    if not panel_price:
        dp = (synth.get("dashboard", {}) or {}).get("data_perspective", {}) or {}
        panel_price = parse_yuan(dp.get("price"))
    bp = (synth.get("dashboard", {}) or {}).get("battle_plan") or {}
    bp_stop = parse_yuan(bp.get("stop"))
    bp_target = parse_yuan(bp.get("target"))
    bp_entry = parse_yuan(bp.get("entry"))
    bp_source = "panel"
    if panel_price and (bp_stop is None or bp_target is None):
        bp_stop = round(panel_price * 0.85, 2) if bp_stop is None else bp_stop
        bp_target = round(panel_price * 1.25, 2) if bp_target is None else bp_target
        bp_entry = round(panel_price * 0.92, 2) if bp_entry is None else bp_entry
        bp_source = "derived"
    kline = ((raw.get("dimensions", {}) or {}).get("2_kline", {}) or {}).get("data", {}) or {}
    ind = kline.get("indicators", {}) or {}
    votes, bulls, bears = extract_votes(panel)
    return {
        "code": code, "market": market, "ticker": ticker,
        "score": score,
        "verdict": synth.get("verdict_label"),
        "bulls": bulls, "bears": bears,
        "coverage": coverage,
        "panel_price": panel_price,
        "ma10": ind.get("ma10"), "ma20": ind.get("ma20"),
        "ma5": ind.get("ma5"), "ma60": ind.get("ma60"),
        "battle_plan": {"entry": bp_entry, "stop": bp_stop,
                        "target": bp_target, "source": bp_source},
        "exit_triggers": (synth.get("friendly", {}) or {}).get("exit_triggers"),
        "data_gaps": _extract_data_gaps(cache, raw),
        "source_stats": _extract_source_stats(stats_doc, ticker, today),
        "votes": votes,
        "candles_60d": kline.get("candles_60d"),
        "panel_ok": score is not None,
    }


def compute_levels(uzi, today, days):
    """Per-stock stop/target from UZI analysis (see module docstring).
    Returns (stop, stop_source, target, target_source, prior20h, p20_src).
    Levels are absolute prices anchored at scoring time."""
    price = uzi.get("panel_price")
    bp = uzi.get("battle_plan", {}) or {}
    bp_stop, bp_target = bp.get("stop"), bp.get("target")
    ma10, ma20 = uzi.get("ma10"), uzi.get("ma20")

    if price and ma10 is not None and ma10 < price:
        stop, stop_source = round(float(ma10), 2), "uzi_ma10"
    elif price and ma20 is not None and ma20 < price:
        stop, stop_source = round(float(ma20), 2), "uzi_ma20"
    elif bp_stop is not None:
        stop, stop_source = bp_stop, "battle_plan_stop"
    else:
        stop, stop_source = None, "missing"

    p20h, p20_src = prior_20d_high(uzi["code"], today, days,
                                   candles=uzi.get("candles_60d"))
    if price and p20h is not None and p20h > price:
        target = round(float(p20h), 2)
        target_source = f"prior20h:{p20_src}"
        if bp_target is not None and target > bp_target:
            target, target_source = bp_target, "battle_plan_target_cap"
    elif bp_target is not None:
        target, target_source = bp_target, "battle_plan_target"
    else:
        target, target_source = None, "missing"
    # Target floor: never sell into a target hugging the entry price.
    # Anchored at the scoring-time panel price (levels are fixed before
    # the fill; the fill lands minutes later near this price).
    if price and target is not None:
        floor = round(float(price) * (1 + TARGET_FLOOR_PCT), 2)
        if target < floor:
            target, target_source = floor, target_source + "+floor5"
    return stop, stop_source, target, target_source, p20h, p20_src


# ---------------------------------------------------------------------------
# Levels + exit stores (shared by driver / monitors / review)
# ---------------------------------------------------------------------------

def levels_path(leg):
    return os.path.join(OUT_DIR, "hybrid_levels.json" if leg == "gt"
                        else "mx_hybrid_levels.json")


def load_levels(leg):
    doc = load_json(levels_path(leg), {"items": []}) or {"items": []}
    return {it["code6"]: it for it in doc.get("items", []) if it.get("code6")}


def upsert_level(leg, entry):
    doc = load_json(levels_path(leg), {"items": []}) or {"items": []}
    items = [x for x in doc.get("items", []) if x.get("code6") != entry["code6"]]
    items.append(entry)
    doc["items"] = items
    doc["updated_at_cst"] = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    save_json(levels_path(leg), doc)


def drop_level(leg, code6):
    doc = load_json(levels_path(leg), {"items": []}) or {"items": []}
    items = [x for x in doc.get("items", []) if x.get("code6") != code6]
    if len(items) != len(doc.get("items", [])):
        doc["items"] = items
        save_json(levels_path(leg), doc)


def exits_path(leg, datestr):
    return os.path.join(OUT_DIR, f"exits_{datestr}.json" if leg == "gt"
                        else f"exits_mx_{datestr}.json")


def append_exit(leg, datestr, record):
    """Append one exit record (dedupe by order_id when present)."""
    path = exits_path(leg, datestr)
    doc = load_json(path, {"date": datestr, "exits": []}) or {"date": datestr, "exits": []}
    exits = doc.get("exits", [])
    oid = record.get("order_id")
    if oid is not None and any(str(e.get("order_id")) == str(oid) for e in exits):
        return False
    exits.append(record)
    doc["exits"] = exits
    save_json(path, doc)
    return True


def load_exits(leg, datestr):
    doc = load_json(exits_path(leg, datestr), {}) or {}
    return doc.get("exits", [])


def fees_est(cost):
    return max(0.0003 * cost, 5.0)


def sell_fees_est(amount):
    return max(0.0003 * amount, 5.0) + 0.0005 * amount


def new_request_id(prefix, code6, datestr):
    return f"{prefix}-{code6}-{datestr}-{uuid.uuid4().hex[:8]}"
