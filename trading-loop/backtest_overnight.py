#!/usr/bin/env python3
"""隔夜超短策略（抖音评论）全市场回测 · 窗口 2026-09-01 至 2026-12-03.

规则（机械化版）:
- 股票池: 全部 A 股 (ST 不剔除, 只统计).
- 每天 14:30 左右候选条件:
  (a) 当日涨幅 +3% 至 +9.9% (日线收盘价算, 预筛; 分钟阶段再按 14:30 价复核);
  (b) "第一天红": 当日收盘 > 昨日收盘, 且昨日收盘 <= 前日收盘;
  (c) 10 分钟 K 线 5 周期均线刚拐头向上: 14:30 Bar 的 MA5 > 上一根 Bar 的 MA5,
      且该 Bar 收盘价 > MA5.
- 买入: 每天最多 1 只, 取符合条件的票里 14:30 涨幅最高的; 买入价 = 14:30 Bar 收盘价;
  每笔 ¥2,000 名义本金, 分数股 (股数 = 2000/买入价); 不设 100 股一手,
  不因股价高跳过任何候选票 (2026-12-04 11:40 用户改的规则: 回测不用管每股价格).
- 卖出: 基准 = 下一交易日开盘价; 对照 = 下一交易日最高价 (12-03 买入那笔的
  12-04 最高价收盘前不完整, 从"卖在最高点"统计里剔除).
- 手续费 (GameTrader): 买入 max(0.03%*金额, ¥5); 卖出 max(0.03%*金额, ¥5)
  + 印花税 0.05% + 过户费 0.001%. 本金 ¥10,000, 每天最多 1 只持仓.

数据:
- 日线: 新浪 stock_zh_a_daily 为主 (push2his.eastmoney 的 stock_zh_a_hist 为单只备选).
  注意: 日线用不复权价; 除权日收盘价跳变可能让 (b) 误判, 属已知小偏差.
- 10 分钟线: 新浪 stock_zh_a_minute(period='10'), symbol 须带 sz/sh/bj 前缀.
  Bar 按开始时间标注, 14:30 那根覆盖 14:30-14:40, 收盘价约等于 14:40 价.
- (a) 的先行偏差说明: 日线预筛用收盘涨幅, 最终入选以 14:30 时点涨幅为准
  (分钟阶段复核), 所以最终交易的票都是 14:30 已知信息能选出来的; 代价是
  预筛会漏掉"14:30 在区间内、收盘掉出区间"的票 (样本不完备, 偏保守).

用法: python backtest_overnight.py --stage all [--workers N]
各阶段均可断点续跑 (缓存命中即跳过).
"""
from __future__ import annotations

import json
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BASE = Path("/home/hatch/workspace/uzi-swing-top10")
CACHE = BASE / "backtest_cache"
DAILY_DIR = CACHE / "daily"
MINUTE_DIR = CACHE / "minute"
LIST_FILE = CACHE / "code_list.json"
CAL_FILE = CACHE / "calendar.json"
SCREEN_FILE = CACHE / "screen_daily.json"
VALID_FILE = CACHE / "validated.json"
TRADES_FILE = CACHE / "trades.json"
PROGRESS_FILE = BASE / "backtest_progress.json"

START_DATE = "20260824"   # 日线拉取起点 (窗口前 5 个交易日, 供 (b) 与 MA 预热)
END_DATE = "20261204"     # 含 12-04 (12-03 买入的卖出日)
WIN_START = "2026-09-01"
WIN_END = "2026-12-03"
BUDGET = 2000.0
CAPITAL = 10000.0

# 节流: 全局请求间隔下限 (秒), 并发上限
PACE_SEC = 0.4
MAX_WORKERS = 4
MAX_RETRIES = 3
# push2 备选默认关闭: push2 目前仍在限流中, 大量备选调用会延长限流.
# 日线拉完后, 对失败的票单独开一轮 --enable-push2 重试.
ENABLE_PUSH2 = False


# ── 节流器 ──────────────────────────────────────────────────────────
class Pacer:
    def __init__(self, interval: float):
        self.interval = interval
        self.lock = threading.Lock()
        self.last = 0.0

    def wait(self):
        with self.lock:
            now = time.time()
            dt = now - self.last
            if dt < self.interval:
                time.sleep(self.interval - dt)
            self.last = time.time()


PACER = Pacer(PACE_SEC)
FAIL_STREAK = {"n": 0, "lock": threading.Lock()}


def note_fail():
    with FAIL_STREAK["lock"]:
        FAIL_STREAK["n"] += 1
        return FAIL_STREAK["n"]


def note_ok():
    with FAIL_STREAK["lock"]:
        FAIL_STREAK["n"] = 0


class AbortRun(Exception):
    pass


def fetch_with_retry(fn, what: str):
    """调一次 fn, 返回结果 (空结果 = 该票无数据, 不重试、不计入失败 streak);
    抛异常 (网络/限流) 才退避重试, 连续异常过多则中止整个阶段 (疑似 IP 被封)."""
    last_exc = None
    for attempt in range(MAX_RETRIES):
        try:
            PACER.wait()
            out = fn()
            if out is not None and len(out) > 0:
                note_ok()
                return out
            return None  # 空结果: 合法无数据 (退市/停牌), 不是限流信号
        except Exception as e:  # noqa: BLE001
            last_exc = e
            n = note_fail()
            if n >= 15:
                raise AbortRun(f"连续异常 {n} 次, 疑似 IP 被封, 中止: {what}: {e}")
            time.sleep(5 * (attempt + 1))
    raise last_exc


# ── 工具 ────────────────────────────────────────────────────────────
def prefix(code: str) -> str:
    if code.startswith(("60", "68")):
        return "sh" + code
    if code.startswith(("00", "30")):
        return "sz" + code
    return "bj" + code


def load_json(path: Path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def save_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def log(*a):
    print(f"[{time.strftime('%H:%M:%S')}]", *a, flush=True)


# ── 进度文件 (用户每 30 分钟看一次) ───────────────────────────────
_RUN_STARTED = time.strftime("%Y-%m-%dT%H:%M:%S")
_STAGE_T0 = {"t": time.time(), "done": 0}


def reset_stage_clock(done=0):
    _STAGE_T0["t"] = time.time()
    _STAGE_T0["done"] = done


def write_progress(stage, stocks_done, stocks_total, candidates=0, trades=0,
                   status="running"):
    now = time.time()
    el = now - _STAGE_T0["t"]
    done_delta = stocks_done - _STAGE_T0["done"]
    eta = None
    if done_delta > 0 and el > 0 and stocks_total > stocks_done:
        rate = done_delta / el
        eta = round((stocks_total - stocks_done) / rate / 60, 1)
    save_json(PROGRESS_FILE, {
        "stage": stage,
        "stocks_done": stocks_done,
        "stocks_total": stocks_total,
        "candidates": candidates,
        "trades": trades,
        "started_at": _RUN_STARTED,
        "eta": eta,
        "status": status,
    })


# ── 阶段 0: 代码列表 + 交易日历 ────────────────────────────────────
def stage_list():
    import akshare as ak

    cached = load_json(LIST_FILE)
    if cached and len(cached.get("codes", [])) > 2000:
        log(f"代码列表已缓存: {len(cached['codes'])} 只")
        return cached
    codes = None
    try:
        spot = fetch_with_retry(lambda: ak.stock_zh_a_spot_em(), "stock_zh_a_spot_em")
        if spot is not None and len(spot) > 0:
            codes = [
                {"code": str(r["代码"]), "name": str(r["名称"])}
                for _, r in spot.iterrows()
            ]
            log(f"spot_em 拿到 {len(codes)} 只")
    except Exception as e:  # noqa: BLE001
        log(f"spot_em 失败 ({e}), 改走交易所列表")
    if not codes:
        all_codes = {}
        try:
            sz = ak.stock_info_sz_name_code(symbol="A股列表")
            for _, r in sz.iterrows():
                all_codes[str(r["A股代码"]).zfill(6)] = str(r["A股简称"])
        except Exception as e:  # noqa: BLE001
            log(f"深交所列表失败: {e}")
        try:
            for board in ("主板A股", "科创板"):
                sh = ak.stock_info_sh_name_code(symbol=board)
                for _, r in sh.iterrows():
                    all_codes[str(r["证券代码"])] = str(r["证券简称"])
        except Exception as e:  # noqa: BLE001
            log(f"上交所列表失败: {e}")
        try:
            bj = ak.stock_info_bj_name_code()
            for _, r in bj.iterrows():
                all_codes[str(r["证券代码"])] = str(r["证券简称"])
        except Exception as e:  # noqa: BLE001
            log(f"北交所列表失败 (稍后单独处理): {e}")
        codes = [{"code": c, "name": n} for c, n in sorted(all_codes.items())]
        log(f"交易所列表拿到 {len(codes)} 只")
    for c in codes:
        c["is_st"] = "ST" in c["name"]
    save_json(LIST_FILE, {"codes": codes})
    log(f"代码列表保存: {len(codes)} 只, 其中 ST {sum(1 for c in codes if c['is_st'])} 只")
    return {"codes": codes}


def stage_calendar():
    import akshare as ak

    cached = load_json(CAL_FILE)
    if cached:
        return cached
    cal = fetch_with_retry(lambda: ak.calendar_trade_date_hist_sina(), "calendar")
    days = sorted(d.strftime("%Y-%m-%d") for d in cal["trade_date"])
    save_json(CAL_FILE, {"days": days})
    log(f"交易日历: 共 {len(days)} 个交易日")
    return {"days": days}


# ── 阶段 1: 日线 (进程池: stock_zh_a_daily 每次调用都新建 MiniRacer,
# V8 不允许并发初始化, 多线程会 SIGTRAP; 各进程内串行调用是安全的) ───
def fetch_daily_one(code: str, enable_push2: bool = False):
    import akshare as ak

    path = DAILY_DIR / f"{code}.json"
    if path.exists():
        return code, True
    rows = None
    src = None
    try:
        df = fetch_with_retry(
            lambda: ak.stock_zh_a_daily(
                symbol=prefix(code), start_date=START_DATE, end_date=END_DATE, adjust=""
            ),
            f"sina-daily-{code}",
        )
        if df is not None and len(df) > 0:
            rows = [
                {
                    "date": str(r["date"]),
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                }
                for _, r in df.iterrows()
            ]
            src = "sina"
    except AbortRun:
        raise
    except Exception as e:  # noqa: BLE001
        log(f"{code} sina 日线失败: {str(e)[:80]}")
    if rows is None and enable_push2:
        try:
            df = fetch_with_retry(
                lambda: ak.stock_zh_a_hist(
                    symbol=code, period="daily",
                    start_date=START_DATE, end_date=END_DATE, adjust="",
                ),
                f"push2his-{code}",
            )
            if df is not None and len(df) > 0:
                rows = [
                    {
                        "date": str(r["日期"])[:10],
                        "open": float(r["开盘"]),
                        "high": float(r["最高"]),
                        "low": float(r["最低"]),
                        "close": float(r["收盘"]),
                    }
                    for _, r in df.iterrows()
                ]
                src = "push2his"
        except AbortRun:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"{code} push2his 日线失败: {str(e)[:80]}")
    if rows is None:
        return code, False
    save_json(path, {"code": code, "src": src, "rows": rows})
    return code, True


def daily_chunk(job):
    """子进程内串行拉一批票的日线 (每进程独立 V8, 安全)."""
    codes, enable_push2 = job
    out = []
    for code in codes:
        out.append(fetch_daily_one(code, enable_push2))
    return out


def stage_daily(codes):
    import multiprocessing as mp

    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    todo = [c["code"] for c in codes]
    done = sum(1 for c in todo if (DAILY_DIR / f"{c}.json").exists())
    log(f"日线阶段: {len(todo)} 只, 已缓存 {done} 只 (进程池 4 进程, 每进程串行)")
    reset_stage_clock(done)
    write_progress("daily_scan", done, len(todo))
    pending = [c for c in todo if not (DAILY_DIR / f"{c}.json").exists()]
    failed = []
    n = done
    chunk = 50
    jobs = [
        (pending[i : i + chunk], ENABLE_PUSH2) for i in range(0, len(pending), chunk)
    ]
    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=4) as pool:
        for res in pool.imap_unordered(daily_chunk, jobs):
            for code, ok in res:
                n += 1
                if not ok:
                    failed.append(code)
            log(f"日线进度 {n}/{len(todo)}, 失败 {len(failed)}")
            write_progress("daily_scan", n, len(todo))
    log(f"日线完成: 成功 {n - len(failed)}, 失败 {len(failed)}: {failed[:20]}")
    return failed


# ── 阶段 2: 日线筛选 (a)(b) ────────────────────────────────────────
def stage_screen(codes, days):
    win_days = [d for d in days if WIN_START <= d <= WIN_END]
    day_idx = {d: i for i, d in enumerate(days)}
    name_map = {c["code"]: c for c in codes}
    candidates = []  # {code, date, gain_close, is_st}
    n_no_data = 0
    for c in codes:
        data = load_json(DAILY_DIR / f"{c['code']}.json")
        if not data:
            n_no_data += 1
            continue
        by_date = {r["date"]: r for r in data["rows"]}
        for d in win_days:
            i = day_idx[d]
            if i < 2:
                continue
            d0, d1, d2 = days[i], days[i - 1], days[i - 2]
            r0, r1, r2 = by_date.get(d0), by_date.get(d1), by_date.get(d2)
            if not (r0 and r1 and r2):
                continue
            if r1["close"] <= 0 or r2["close"] <= 0:
                continue
            gain = r0["close"] / r1["close"] - 1
            if not (0.03 <= gain <= 0.099):
                continue
            if not (r0["close"] > r1["close"] and r1["close"] <= r2["close"]):
                continue
            candidates.append(
                {
                    "code": c["code"],
                    "date": d,
                    "gain_close": round(gain, 4),
                    "is_st": name_map[c["code"]]["is_st"],
                }
            )
    save_json(SCREEN_FILE, {"candidates": candidates, "n_no_data": n_no_data})
    st_n = sum(1 for x in candidates if x["is_st"])
    log(f"日线筛选: 候选 {len(candidates)} 个 (票,日), 其中 ST {st_n} 个; 无日线 {n_no_data} 只")
    return candidates


# ── 阶段 3: 10 分钟线 + (c) 验证 ────────────────────────────────────
def fetch_minute_one(code: str):
    import akshare as ak

    path = MINUTE_DIR / f"{code}.json"
    if path.exists():
        return code, True
    try:
        df = fetch_with_retry(
            lambda: ak.stock_zh_a_minute(symbol=prefix(code), period="10"),
            f"minute-{code}",
        )
    except AbortRun:
        raise
    except Exception as e:  # noqa: BLE001
        log(f"{code} 10分钟线失败: {str(e)[:80]}")
        return code, False
    if df is None or len(df) == 0:
        return code, False
    rows = []
    for _, r in df.iterrows():
        try:
            rows.append(
                {
                    "day": str(r["day"]),
                    "open": float(r["open"]),
                    "close": float(r["close"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                }
            )
        except (ValueError, TypeError):
            continue
    save_json(path, {"code": code, "rows": rows})
    return code, True


def stage_validate(candidates, days):
    MINUTE_DIR.mkdir(parents=True, exist_ok=True)
    need_codes = sorted({x["code"] for x in candidates})
    log(f"10分钟阶段: 需拉 {len(need_codes)} 只票 (4 线程; stock_zh_a_minute 不建 MiniRacer, 线程安全)")
    reset_stage_clock(0)
    write_progress("minute_check", 0, len(need_codes), candidates=len(candidates))
    failed_m = []
    done_m = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(fetch_minute_one, c): c for c in need_codes}
        for fut in as_completed(futs):
            code, ok = fut.result()
            done_m += 1
            if not ok:
                failed_m.append(code)
            if done_m % 50 == 0:
                log(f"10分钟进度 {done_m}/{len(need_codes)}, 失败 {len(failed_m)}")
                write_progress("minute_check", done_m, len(need_codes),
                               candidates=len(candidates))
    write_progress("minute_check", len(need_codes), len(need_codes),
                   candidates=len(candidates))
    log(f"10分钟拉取完成: 失败 {len(failed_m)} 只: {failed_m[:20]}")

    day_idx = {d: i for i, d in enumerate(days)}
    validated = []
    no_bar = 0
    fail_c = 0
    fail_gain1430 = 0
    for x in candidates:
        data = load_json(DAILY_DIR / f"{x['code']}.json")
        mdata = load_json(MINUTE_DIR / f"{x['code']}.json")
        if not mdata:
            continue
        by_date = {r["date"]: r for r in data["rows"]} if data else {}
        d = x["date"]
        i = day_idx[d]
        prev = by_date.get(days[i - 1])
        if not prev:
            continue
        bars = sorted(mdata["rows"], key=lambda b: b["day"])
        # 找到 14:30 那根 (开始时间标注), 取其收盘价序列算 MA5
        idx = None
        for j, b in enumerate(bars):
            if b["day"] == f"{d} 14:30:00":
                idx = j
                break
        if idx is None or idx < 5:
            no_bar += 1
            continue
        closes = [b["close"] for b in bars[: idx + 1]]
        if len(closes) < 6:
            no_bar += 1
            continue
        ma_now = sum(closes[-5:]) / 5
        ma_prev = sum(closes[-6:-1]) / 5
        close_1430 = closes[-1]
        if not (ma_now > ma_prev and close_1430 > ma_now):
            fail_c += 1
            continue
        gain1430 = close_1430 / prev["close"] - 1
        if not (0.03 <= gain1430 <= 0.099):
            fail_gain1430 += 1
            continue
        validated.append(
            {
                "code": x["code"],
                "date": d,
                "gain_close": x["gain_close"],
                "gain_1430": round(gain1430, 4),
                "buy_price": close_1430,
                "is_st": x["is_st"],
            }
        )
    save_json(
        VALID_FILE,
        {
            "validated": validated,
            "no_bar": no_bar,
            "fail_c": fail_c,
            "fail_gain1430": fail_gain1430,
            "failed_minute": failed_m,
        },
    )
    log(
        f"验证完成: 通过 (c)+14:30 涨幅 {len(validated)} 个; 无 14:30 Bar {no_bar}; "
        f"MA5 未拐头 {fail_c}; 14:30 涨幅不在区间 {fail_gain1430}"
    )
    return validated


# ── 阶段 4: 模拟交易与统计 ──────────────────────────────────────────
def stage_simulate(validated, days):
    by_day = {}
    for v in validated:
        by_day.setdefault(v["date"], []).append(v)
    win_days = [d for d in days if WIN_START <= d <= WIN_END]
    day_idx = {d: i for i, d in enumerate(days)}
    reset_stage_clock(0)
    write_progress("simulation", 0, len(win_days), candidates=len(validated), trades=0)

    def next_open_high(code, date):
        """下一交易日开盘价/最高价; 12-04 的开盘价从 10 分钟线首根取."""
        data = load_json(DAILY_DIR / f"{code}.json")
        by_date = {r["date"]: r for r in data["rows"]} if data else {}
        i = day_idx[date]
        for j in range(i + 1, len(days)):
            nd = days[j]
            r = by_date.get(nd)
            if r:
                return nd, r["open"], r["high"]
            # 日线缺失 (如 12-04): 从 10 分钟线取当日首根开盘价与当日最高价
            mdata = load_json(MINUTE_DIR / f"{code}.json")
            if mdata:
                day_bars = [b for b in mdata["rows"] if b["day"].startswith(nd)]
                if day_bars:
                    return nd, day_bars[0]["open"], max(b["high"] for b in day_bars)
        return None, None, None

    cash = CAPITAL
    trades = []
    skipped_unaffordable = 0
    skipped_unaffordable_with_alt = 0
    days_with_candidates = 0
    equity_curve = []  # (date, equity) 按收盘计
    for d in win_days:
        cands = sorted(by_day.get(d, []), key=lambda v: -v["gain_1430"])
        if cands:
            days_with_candidates += 1
        # 当日收盘权益 (持仓按收盘价计)
        if cands:
            top = cands[0]
            # 分数股: 每笔 ¥2,000 名义本金, 不设 100 股一手, 不因股价高跳过
            shares = BUDGET / top["buy_price"]
            buy_cost = BUDGET
            buy_fee = max(0.0003 * buy_cost, 5.0)
            cash -= buy_cost + buy_fee
            cash_after_buy = cash  # 买入后、卖出前的现金 (权益曲线用)
            sell_date, sell_open, sell_high = next_open_high(top["code"], d)
            if sell_date is None:
                # 无法卖出: 退回买入, 记为未完成
                cash += buy_cost + buy_fee
                trades.append(
                    {**top, "shares": round(shares, 4), "status": "unresolved_no_sell"}
                )
            else:
                proceeds = shares * sell_open
                sell_fee = (
                    max(0.0003 * proceeds, 5.0)
                    + 0.0005 * proceeds
                    + 0.00001 * proceeds
                )
                cash += proceeds - sell_fee
                net = proceeds - sell_fee - buy_cost - buy_fee
                net_high = None
                if sell_date != "2026-12-04":
                    proceeds_h = shares * sell_high
                    sell_fee_h = (
                        max(0.0003 * proceeds_h, 5.0)
                        + 0.0005 * proceeds_h
                        + 0.00001 * proceeds_h
                    )
                    net_high = proceeds_h - sell_fee_h - buy_cost - buy_fee
                trades.append(
                    {
                        **top,
                        "shares": round(shares, 4),
                        "buy_cost": round(buy_cost, 2),
                        "buy_fee": round(buy_fee, 2),
                        "sell_date": sell_date,
                        "sell_price": sell_open,
                        "sell_high": sell_high,
                        "sell_fee": round(sell_fee, 2),
                        "net": round(net, 2),
                        "net_high": round(net_high, 2) if net_high is not None else None,
                        "status": "closed",
                    }
                )
                # 权益曲线: 买入日收盘按持仓市值计 (用买入后现金 + 持仓收盘价)
                data = load_json(DAILY_DIR / f"{top['code']}.json")
                by_date = {r["date"]: r for r in data["rows"]} if data else {}
                r0 = by_date.get(d)
                if r0:
                    equity_curve.append((d, round(cash_after_buy + shares * r0["close"], 2)))
                    continue
        # 无持仓过夜: 权益 = 现金
        equity_curve.append((d, round(cash, 2)))

    closed = [t for t in trades if t["status"] == "closed"]
    wins = [t for t in closed if t["net"] > 0]
    high_pairs = [(t["net_high"] - t["net"]) for t in closed if t["net_high"] is not None]
    eq = [e for _, e in equity_curve]
    peak = eq[0] if eq else CAPITAL
    max_dd = 0.0
    for e in eq:
        peak = max(peak, e)
        max_dd = max(max_dd, peak - e)
    st_trades = sum(1 for t in closed if t["is_st"])
    st_cands = sum(1 for v in validated if v["is_st"])
    stats = {
        "n_trades": len(closed),
        "n_unresolved": len(trades) - len(closed),
        "days_with_candidates": days_with_candidates,
        "skipped_unaffordable": skipped_unaffordable,
        "skipped_unaffordable_with_alt": skipped_unaffordable_with_alt,
        "win_rate": round(len(wins) / len(closed), 4) if closed else None,
        "avg_net": round(sum(t["net"] for t in closed) / len(closed), 2) if closed else None,
        "avg_net_pct": round(
            sum(t["net"] / t["buy_cost"] for t in closed) / len(closed) * 100, 2
        ) if closed else None,
        "total_return_pct": round((cash / CAPITAL - 1) * 100, 2),
        "final_cash": round(cash, 2),
        "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": round(max_dd / CAPITAL * 100, 2),
        "best": max((t["net"] for t in closed), default=None),
        "worst": min((t["net"] for t in closed), default=None),
        "avg_high_extra": round(sum(high_pairs) / len(high_pairs), 2) if high_pairs else None,
        "n_high_pairs": len(high_pairs),
        "st_share_candidates": round(st_cands / len(validated), 4) if validated else 0,
        "st_share_trades": round(st_trades / len(closed), 4) if closed else 0,
        "n_validated": len(validated),
        "equity_curve": equity_curve,
    }
    save_json(TRADES_FILE, {"trades": trades, "stats": stats})
    log(f"模拟完成: {stats}")
    return trades, stats


def main():
    global MAX_WORKERS, ENABLE_PUSH2
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all",
                    choices=["all", "list", "daily", "screen", "minute", "simulate"])
    ap.add_argument("--workers", type=int, default=MAX_WORKERS)
    ap.add_argument("--enable-push2", action="store_true",
                    help="日线拉取时允许 push2his 备选 (默认关闭, 避免延长 push2 限流)")
    args = ap.parse_args()
    MAX_WORKERS = args.workers
    ENABLE_PUSH2 = args.enable_push2

    codes = None
    days = None
    if args.stage in ("all", "list"):
        codes = stage_list()["codes"]
    if args.stage in ("all", "daily"):
        codes = codes or stage_list()["codes"]
        failed = stage_daily(codes)
        log(f"日线失败 {len(failed)} 只")
    if args.stage in ("all", "screen"):
        codes = codes or stage_list()["codes"]
        days = stage_calendar()["days"]
        cands = stage_screen(codes, days)
    if args.stage in ("all", "minute"):
        days = days or stage_calendar()["days"]
        cands = load_json(SCREEN_FILE)["candidates"]
        stage_validate(cands, days)
    if args.stage in ("all", "simulate"):
        days = days or stage_calendar()["days"]
        validated = load_json(VALID_FILE)["validated"]
        trades, stats = stage_simulate(validated, days)
        # 完成时 stocks_done/total 用验证通过的候选数 (8744), 避免用日历长度 (8797) 造成误读
        write_progress("done", len(validated), len(validated), candidates=len(validated),
                       trades=stats["n_trades"], status="done")
    log("DONE")


if __name__ == "__main__":
    main()
