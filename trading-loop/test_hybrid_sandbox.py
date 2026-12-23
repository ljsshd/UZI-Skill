"""Sandbox test suite for the hybrid loop (2026-12-07 build).

Everything runs against fakes/fixtures in /tmp: zero live orders,
zero writes to the real goal hidden_files (HYBRID_OUT_DIR /
MX_OUT_DIR / REVIEW_OUT_DIR point at temp dirs; the driver screen
file goes to a temp BASE). Run:

  python3 test_hybrid_sandbox.py

Prints PASS/FAIL per check and a final count; exit 1 on any failure.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

TMP = "/tmp/hybrid_sandbox"
if os.path.isdir(TMP):
    shutil.rmtree(TMP)  # self-cleaning: every run starts from scratch
OUT = os.path.join(TMP, "out")
TOP10 = os.path.join(TMP, "top10")
CACHE = os.path.join(TMP, "uzi_cache")
for d in (OUT, TOP10, CACHE, os.path.join(TOP10, "backtest_cache/daily")):
    os.makedirs(d, exist_ok=True)
shutil.copy(os.path.expanduser(
    "~/workspace/uzi-swing-top10/backtest_cache/calendar.json"),
    os.path.join(TOP10, "backtest_cache/calendar.json"))

os.environ["HYBRID_OUT_DIR"] = OUT
os.environ["HYBRID_TOP10_DIR"] = TOP10
os.environ["HYBRID_CACHE_DIR"] = CACHE
os.environ["MX_OUT_DIR"] = OUT
os.environ["MX_TOP10_DIR"] = TOP10

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402
import mx_api  # noqa: E402
import screen_intraday  # noqa: E402
import afternoon_hybrid as ah  # noqa: E402
import watch_stops_mx  # noqa: E402

ah.BASE = TOP10  # screen file lands in temp dir

CHECKS = []


def chk(name, cond, detail=""):
    CHECKS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


def save(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeMX:
    STATUS_REPORTED = 2
    STATUS_FILLED = 4
    STATUS_CANCELLED = 8
    STATUS_REJECTED = 9
    TERMINAL_STATUSES = {4, 8, 9}
    FIXTURE = None
    MX_CAP = 20000.0

    def __init__(self, positions=None, orders=None, quotes=None, enabled=False,
                 id_prefix="mx-fake"):
        self.positions = positions or []  # normalized dicts
        self.orders = orders or []
        self.quotes = quotes or {}
        self._enabled = enabled
        self.placed = []
        self._n = 0
        self.id_prefix = id_prefix
        self._state = {"buys": [], "sells": []}

    # calendar passthrough
    def load_calendar(self):
        return hc.load_calendar()

    def is_trading_day(self, today, days):
        return hc.is_trading_day(today, days)

    def mx_hybrid_enabled(self):
        return self._enabled

    def mx_balance(self):
        return {"acc_name": "模拟组合3576653",
                "avail_yuan": 1000000.0, "total_yuan": 1000000.0}

    def mx_positions(self):
        return {"positions": copy.deepcopy(self.positions), "pos_value_yuan": 0}

    def mx_orders(self):
        return copy.deepcopy(self.orders)

    def buy_info_for(self, code, orders=None, state=None):
        # Mirror real mx_api.buy_info_for: returns (buy_date, fill_price).
        for o in reversed(self.orders):
            if o.get("code") == code and o.get("side") == "buy" and o.get("status") == 4:
                return o.get("date"), o.get("fill_price")
        return None, None

    def load_state(self):
        return {"buys": [], "sells": []}

    def spent_yuan(self, positions):
        total = 0.0
        for p in positions:
            total += (p.get("cost_price") or 0) * (p.get("qty") or 0)
        return round(total, 2), "cost"

    def mx_trade(self, side, code6, price, qty, market):
        self._n += 1
        oid = f"{self.id_prefix}-{self._n}"
        px = self.quotes.get(code6, price)
        order = {"order_id": oid, "code": code6, "symbol": hc.symbol_of(code6),
                 "name": code6, "side": side, "status": 4, "qty": qty,
                 "filled_qty": qty, "price": px, "fill_price": px,
                 "date": "2026-12-08", "pending": False, "_raw": {}}
        self.orders.append(order)
        self.placed.append(order)
        if side == "buy":
            self.positions.append({"code": code6, "symbol": hc.symbol_of(code6),
                                   "name": code6, "qty": qty, "available": 0,
                                   "cost_price": px, "cur_price": px})
        else:
            for p in self.positions:
                if p["code"] == code6:
                    p["qty"] -= qty
                    p["available"] = max(0, (p["available"] or 0) - qty)
            self.positions = [p for p in self.positions if p["qty"] > 0]
        return True, oid, 4, {"code": "200"}

    def load_json(self, path, default=None):
        return hc.load_json(path, default)

    def save_json(self, path, obj):
        hc.save_json(path, obj)

    def load_state(self):
        return copy.deepcopy(self._state)

    def save_state(self, state):
        self._state = copy.deepcopy(state)


def write_uzi_cache(code, market, *, score, coverage, price, ma10, ma20,
                    bp_stop, bp_target, candles=None, gaps=None):
    d = os.path.join(CACHE, f"{code}.{market}")
    os.makedirs(d, exist_ok=True)
    synth = {"overall_score": score, "verdict_label": "测试",
             "buy_zones": {"youzi": {"price": price}},
             "dashboard": {"battle_plan": {"entry": round(price * 0.92, 2),
                                           "stop": bp_stop, "target": bp_target}}}
    if score is None:
        synth.pop("overall_score")
    save(os.path.join(d, "synthesis.json"), synth)
    save(os.path.join(d, "panel.json"), {
        "signal_distribution": {"bullish": 7, "bearish": 3},
        "investors": [{"investor_id": "v1", "name": "甲投票人", "signal": "bullish",
                       "score": 80, "confidence": 0.7, "verdict": "buy",
                       "abstention_category": None, "skip_reason": None,
                       "headline": "测试"}]})
    save(os.path.join(d, "raw_data.json"), {
        "_integrity": {"coverage_pct": coverage},
        "dimensions": {"2_kline": {"data": {
            "indicators": {"ma5": price, "ma10": ma10, "ma20": ma20, "ma60": price},
            "candles_60d": candles or []}}}})
    save(os.path.join(d, "_data_gaps.json"),
         {"tasks": [{"dim": g} for g in (gaps or ["14_moat"])]})


def candles_prior20h(today, days, high):
    want = hc.trading_days_before(today, days, 20)
    return [{"date": d, "open": high - 1, "high": high, "low": high - 2,
             "close": high - 0.5} for d in want]


# ---------------------------------------------------------------------------
# 1. MX parser (today's real shapes)
# ---------------------------------------------------------------------------

def test_mx_parser():
    raw = {"id": "263404800000036001", "type": 5, "status": 2, "dbStatus": 1,
           "time": 1796607000, "secCode": "002197", "secMkt": 0, "drt": 1,
           "priceDec": 2, "price": 911, "count": 100, "tradeCount": 0,
           "tradePrice": 0, "secName": "证通电子"}
    o = mx_api.normalize_order(raw)
    chk("mx: orderID/qty/price/side normalized",
        o["order_id"] == "263404800000036001" and o["qty"] == 100
        and o["price"] == 9.11 and o["side"] == "buy" and o["fill_price"] is None)
    chk("mx: orderID extracted from /trade data",
        mx_api.pick({"orderID": "263404800000036001"}, "orderID", "orderId", "id")
        == "263404800000036001")
    chk("mx: hybrid buys disabled by default", mx_api.mx_hybrid_enabled() is False)


# ---------------------------------------------------------------------------
# 2. Level computation fallbacks
# ---------------------------------------------------------------------------

def test_levels():
    days = hc.load_calendar()
    today = "2026-12-08"
    base = {"code": "300001", "panel_price": 20.0,
            "battle_plan": {"stop": 17.0, "target": 25.0}}

    u = {**base, "ma10": 18.5, "ma20": 17.0,
         "candles_60d": candles_prior20h(today, days, 24.0)}
    stop, ss, target, ts, p20, _ = hc.compute_levels(u, today, days)
    chk("levels: MA10 stop + prior20H target",
        (stop, ss, target, ts) == (18.5, "uzi_ma10", 24.0, "prior20h:uzi_candles_60d"),
        f"{stop} {ss} {target} {ts}")

    u = {**base, "ma10": 22.0, "ma20": 19.0,
         "candles_60d": candles_prior20h(today, days, 24.0)}
    stop, ss, *_ = hc.compute_levels(u, today, days)
    chk("levels: MA10 above price -> MA20", (stop, ss) == (19.0, "uzi_ma20"))

    u = {**base, "ma10": None, "ma20": 21.0,
         "candles_60d": candles_prior20h(today, days, 24.0)}
    stop, ss, *_ = hc.compute_levels(u, today, days)
    chk("levels: MA10 missing + MA20 above -> battle_plan stop",
        (stop, ss) == (17.0, "battle_plan_stop"))

    u = {**base, "ma10": 18.5, "ma20": 17.0,
         "candles_60d": candles_prior20h(today, days, 30.0)}
    _, _, target, ts, _, _ = hc.compute_levels(u, today, days)
    chk("levels: prior20H capped at battle_plan target",
        (target, ts) == (25.0, "battle_plan_target_cap"))

    u = {**base, "ma10": 18.5, "ma20": 17.0,
         "candles_60d": candles_prior20h(today, days, 19.5)}
    _, _, target, ts, _, _ = hc.compute_levels(u, today, days)
    chk("levels: no overhead resistance -> battle_plan target",
        (target, ts) == (25.0, "battle_plan_target"))

    u = {**base, "ma10": 18.5, "ma20": 17.0,
         "candles_60d": candles_prior20h(today, days, 20.6)}
    _, _, target, ts, _, _ = hc.compute_levels(u, today, days)
    chk("levels: target floor +5% lifts hugging target",
        (target, ts) == (21.0, "prior20h:uzi_candles_60d+floor5"),
        f"{target} {ts}")

    u = {**base, "panel_price": 7.74, "ma10": 7.21, "ma20": 7.0,
         "battle_plan": {"stop": 6.58, "target": 9.68},
         "candles_60d": candles_prior20h(today, days, 8.11)}
    _, _, target, ts, _, _ = hc.compute_levels(u, today, days)
    chk("levels: Bailong-like target 8.11 -> floor 8.13 at panel price",
        (target, ts) == (8.13, "prior20h:uzi_candles_60d+floor5"),
        f"{target} {ts}")

    # daily-bars fallback (no candles): write cache rows for 300099
    want = hc.trading_days_before(today, days, 20)
    save(os.path.join(TOP10, "backtest_cache/daily/300099.json"),
         {"code": "300099", "src": "test",
          "rows": [{"date": d, "open": 9, "high": 23.0, "low": 8, "close": 9.5}
                   for d in want]})
    u = {**base, "code": "300099", "ma10": 18.5, "ma20": 17.0, "candles_60d": []}
    _, _, target, ts, _, _ = hc.compute_levels(u, today, days)
    chk("levels: prior20H from daily bars fallback",
        (target, ts) == (23.0, "prior20h:daily_bars"), f"{target} {ts}")


# ---------------------------------------------------------------------------
# 3. Intraday screen funnel
# ---------------------------------------------------------------------------

def test_screen():
    today = "2026-12-08"
    days = hc.load_calendar()
    chk("screen: non-trading day -> None",
        screen_intraday.run_screen("2026-12-05", days=days) is None)

    def bars(closes):
        out = {}
        times = ["09:40", "09:50", "10:00", "10:10", "10:20", "10:30",
                 "10:40", "10:50", "11:00", "11:10", "11:20", "11:30",
                 "13:10", "13:20", "13:30", "13:40", "13:50", "14:00",
                 "14:10", "14:20", "14:30"]
        for t, c in zip(times, closes):
            out[f"{today} {t}:00"] = c
        return out

    rising = [10.0] * 11 + [10.1, 10.2, 10.3, 10.4, 10.5, 10.55, 10.6, 10.6, 10.6, 10.65]
    flat = [10.6] * 21

    def gainer(code, name, trade, settle, pct):
        return {"code": code, "name": name, "trade": trade, "settlement": settle,
                "changepercent": pct, "market": "SZ"}

    gainers = [
        gainer("300101", "甲", 10.65, 10.0, 6.5),      # valid
        gainer("300102", "乙", 9.9, 10.0, 5.0),        # not_up_today (trade<=settle)
        gainer("300103", "丙", 10.65, 10.0, 6.5),      # not_first_day_up
        gainer("300104", "丁", 10.65, 10.0, 6.5),      # no_daily_data
        gainer("300105", "戊", 10.65, 10.0, 6.5),      # fail_ma5 (flat)
        gainer("300106", "己", 11.2, 10.0, 6.5),       # fail_gain1430 (12%)
        gainer("300107", "庚", 10.65, 10.0, 6.5),      # no_1430_bar
    ]
    # 11 more valid names to exercise ranking/top10 cutoff
    for i in range(11):
        gainers.append(gainer(f"3002{i:02d}", f"排名{i}", 10.65, 10.0, 6.5))

    def gainers_fn(band_rejects=None):
        if band_rejects is not None:
            band_rejects.append({"code": "300199", "name": "涨停", "trade": 11.0,
                                 "settlement": 10.0, "changepercent": 10.02,
                                 "market": "SZ", "is_st": False,
                                 "reason": "gain_out_of_band",
                                 "detail": "pct 10.02 > 9.9"})
        return gainers

    def close_fn(code, d1, d2):
        if code == "300103":
            return 10.0, 9.0      # yesterday > day-before
        if code == "300104":
            return None, None
        return 10.0, 10.0

    def minute_fn(code, t, datestr, refresh=False):
        if code == "300105":
            return bars(flat)
        if code == "300106":
            return bars([10.0] * 20 + [11.2])
        if code == "300107":
            b = bars(rising)
            del b[f"{today} 14:30:00"]
            return b
        return bars(rising)

    doc = screen_intraday.run_screen(today, gainers_fn=gainers_fn,
                                     minute_fn=minute_fn, close_fn=close_fn,
                                     sleep_fn=lambda s: None, days=days)
    st = doc["stages"]
    chk("screen: stages counted",
        st["gainers_3_9.9"] == len(gainers) and st["no_daily_data"] == 1
        and st["fail_ma5"] == 1 and st["fail_gain1430"] == 1
        and st["no_1430_bar"] == 1, str(st))
    chk("screen: validated 12, top10 = 10",
        st["validated"] == 12 and len(doc["top10"]) == 10, str(st))
    reasons = {(f["code"], f["reason"]) for f in doc["funnel"]}
    chk("screen: funnel reasons recorded",
        ("300199", "gain_out_of_band") in reasons
        and ("300102", "not_up_today") in reasons
        and ("300103", "not_first_day_up") in reasons
        and ("300104", "no_daily_data") in reasons
        and ("300105", "fail_ma5") in reasons
        and ("300106", "fail_gain1430") in reasons
        and ("300107", "no_1430_bar") in reasons)
    below = [f for f in doc["funnel"] if f["reason"] == "ranked_below_top10"]
    chk("screen: ranks 11-12 recorded below cutoff", len(below) == 2)
    selected = [f for f in doc["funnel"] if f["outcome"] == "selected"]
    chk("screen: funnel schema matches screen_live (stage/outcome/rank)",
        len(selected) == 10
        and all(f["stage"] == "validated" and f["rank"] for f in selected)
        and {f["stage"] for f in doc["funnel"]} <= {"band", "ab", "minute", "validated"})
    chk("screen: top10 schema fields",
        all(set(t) >= {"code", "name", "market", "gain_close", "gain_1430",
                       "buy_price_1430", "is_st"} for t in doc["top10"]))


# ---------------------------------------------------------------------------
# 4. Afternoon driver end-to-end (live-sim with fakes)
# ---------------------------------------------------------------------------

DRIVER_STOCKS = [
    # code, name, score, cov, price, ma10, ma20, bp_stop, bp_target, p20h, is_st
    ("300001", "甲", 72, 92, 20.0, 18.5, 17.0, 17.0, 25.0, 24.0, False),
    ("300002", "乙", 80, 90, 50.0, 55.0, 48.0, 42.5, 62.5, 49.0, False),
    ("300003", "丙", 70, 80, 10.0, 9.5, 9.0, 8.5, 12.5, 11.0, False),
    ("300004", "ST丁", 75, 95, 5.0, 4.6, 4.4, 4.25, 6.25, 5.6, True),
    ("300005", "戊", 68, 90, 10.0, 9.2, 8.8, 8.5, 12.5, 11.5, False),
    ("300006", "己", 66, 88, 15.0, None, 16.0, 12.75, 18.75, 30.0, False),
    ("300007", "庚", 90, 99, 30.0, 28.0, 26.0, 25.5, 37.5, 33.0, False),
    ("300008", "辛", 67, 90, 12.0, 11.0, 10.5, 10.2, 15.0, 13.0, False),
    ("300009", "壬", 66, 90, 8.0, 7.5, 7.0, 6.8, 10.0, 9.0, False),
    ("300010", "癸", None, 90, 10.0, 9.0, 8.5, 8.5, 12.5, 11.0, False),
]
DRIVER_QUOTES = {"300099": 26.0, "300098": 21.0, "300001": 20.5, "300002": 50.5,
                 "300003": 10.0, "300004": 5.0, "300005": 11.6, "300006": 15.2,
                 "300007": 30.0, "300008": 12.0, "300009": 8.0, "300010": 10.0}


def driver_screen_doc():
    return {"date": "2026-12-08", "stages": {"validated": 10},
            "top10": [{"code": s[0], "name": s[1], "market": "SZ", "close": s[4],
                       "gain_1430": 0.05, "prev_close": s[4] / 1.05,
                       "ma5_1430": s[4], "is_st": s[10]} for s in DRIVER_STOCKS]}


def make_driver_deps(today, fake_mx, clock):
    days = hc.load_calendar()
    specs = {s[0]: s for s in DRIVER_STOCKS}

    def uzi_runner(ticker, code):
        s = specs[code]
        write_uzi_cache(code, "SZ", score=s[2], coverage=s[3], price=s[4],
                        ma10=s[5], ma20=s[6], bp_stop=s[7], bp_target=s[8],
                        candles=candles_prior20h(today, days, s[9]))
        clock.sleep(145)
        return {"rc": 0, "seconds": 145, "rate_limited": False}

    def seed_fn():
        watch_stops_mx.main(["--check-only", today],
                            now_override=clock.now(), mx=fake_mx,
                            quotes_fn=lambda syms: {
                                s.split(".")[0]: (DRIVER_QUOTES[s.split(".")[0]],) * 3
                                for s in syms},
                            sleep_fn=lambda s: None)

    # Sheet 4: pin sequential lanes so the designed 145s/stock timeline
    # assertions stay exact; concurrency covered in test_sheet4_sandbox.py.
    return ah.Deps(clock=clock, score_workers=1,
                   quotes_fn=lambda syms: {s.split(".")[0]: (DRIVER_QUOTES[s.split(".")[0]],) * 3
                                           for s in syms},
                   uzi_runner=uzi_runner,
                   screen_fn=lambda t: driver_screen_doc(),
                   seed_fn=seed_fn, mx=fake_mx)


def test_driver_live_sim():
    today = "2026-12-08"
    fake_mx = FakeMX(positions=[{"code": "300098", "symbol": "300098.SZ", "name": "妙想旧仓",
                                 "qty": 100, "available": 100, "cost_price": 20.0,
                                 "cur_price": 21.0}],
                     orders=[{"order_id": "mx-buy-300098", "code": "300098",
                              "symbol": "300098.SZ", "name": "妙想旧仓", "side": "buy",
                              "status": 4, "qty": 100, "filled_qty": 100, "price": 20.0,
                              "fill_price": 20.0, "date": "2026-12-07",
                              "pending": False, "_raw": {}}],
                     quotes=DRIVER_QUOTES, enabled=False)
    hc.upsert_level("mx", {"symbol": "300098.SZ", "code6": "300098", "name": "妙想旧仓",
                           "buy_date": "2026-12-07", "fill_price": 20.0, "fill_qty": 100,
                           "stop": 18.5, "target": 24.0, "stop_source": "uzi_ma10",
                           "target_source": "prior20h:uzi_candles_60d", "score": 71})
    clock = ah.SimClock(datetime(2026, 12, 8, 14, 31, tzinfo=hc.CST))
    deps = make_driver_deps(today, fake_mx, clock)
    rc = ah.run(today, live=True, deps=deps)
    chk("driver: exit 0", rc == 0, f"rc={rc}")

    trace = load(os.path.join(OUT, "afternoon_mx_20261208.json"))
    chk("driver: no GameTrader trace written",
        not os.path.exists(os.path.join(OUT, "afternoon_20261208.json")))
    chk("driver: 3 would-buys by score (庚/乙/甲, MX cap sizing)",
        [b["code"] for b in trace["buys"]] == ["300007", "300002", "300001"],
        str([b["code"] for b in trace["buys"]]))
    dec = {s["code"]: s["decision"] for s in trace["stocks"]}
    chk("driver: skip reasons",
        dec["300003"]["skip_reason"] == "low_coverage"
        and dec["300004"]["skip_reason"] == "st_excluded"
        and dec["300005"]["skip_reason"] == "fill_outside_levels"
        and dec["300006"]["skip_reason"] == "slots_full"
        and dec["300009"]["skip_reason"] == "scored_too_late"
        and dec["300010"]["skip_reason"] == "panel_failed",
        json.dumps({k: v.get("skip_reason") for k, v in dec.items()}, ensure_ascii=False))
    lv = {s["code"]: s for s in trace["stocks"]}
    chk("driver: levels 甲 MA10/prior20H",
        lv["300001"]["stop"] == 18.5 and lv["300001"]["stop_source"] == "uzi_ma10"
        and lv["300001"]["target"] == 24.0)
    chk("driver: levels 乙 MA20 fallback + bp target",
        lv["300002"]["stop"] == 48.0 and lv["300002"]["stop_source"] == "uzi_ma20"
        and lv["300002"]["target"] == 62.5
        and lv["300002"]["target_source"] == "battle_plan_target")
    chk("driver: levels 己 bp stop + capped target",
        lv["300006"]["stop"] == 12.75
        and lv["300006"]["stop_source"] == "battle_plan_stop"
        and lv["300006"]["target"] == 18.75
        and lv["300006"]["target_source"] == "battle_plan_target_cap")
    chk("driver: votes + data_gaps in trace",
        bool(lv["300001"]["votes"]) and lv["300001"]["data_gaps"] == ["14_moat"])
    exits = hc.load_exits("mx", "20261208")
    chk("driver: MX sweep exit traced",
        len(exits) == 1 and exits[0]["code6"] == "300098"
        and exits[0]["reason"] == "close_exit", str(exits))

    mx_trace = load(os.path.join(OUT, "afternoon_mx_20261208.json"))
    mx_sells = [o for o in fake_mx.placed if o["side"] == "sell"]
    mx_buys_placed = [o for o in fake_mx.placed if o["side"] == "buy"]
    chk("driver MX: sweep sold Day-1 (sell side not gated)",
        len(mx_sells) == 1 and mx_sells[0]["code"] == "300098")
    chk("driver MX: buys disabled -> zero buy orders, would-buys traced",
        not mx_buys_placed
        and all(b["status"] == "mx_disabled_would_buy" for b in mx_trace["buys"])
        and len(mx_trace["buys"]) == 3, str([b["status"] for b in mx_trace["buys"]]))
    chk("driver: DECISIONS hybrid entry appended once",
        open(os.path.join(OUT, "DECISIONS.md"), encoding="utf-8").read()
        .count("混合版切换：下午买入、次日卖出") == 1)
    return fake_mx


def test_driver_dry_run():
    today = "2026-12-09"
    fake_mx = FakeMX(quotes=DRIVER_QUOTES, enabled=False)
    clock = ah.SimClock(datetime(2026, 12, 9, 14, 31, tzinfo=hc.CST))
    deps = make_driver_deps(today, fake_mx, clock)
    rc = ah.run(today, live=False, deps=deps)
    chk("dry-run: exit 0", rc == 0, f"rc={rc}")
    trace = load(os.path.join(OUT, "afternoon_mx_20261209.json"))
    chk("dry-run: would-buys recorded, zero orders placed",
        trace["mode"] == "dry-run" and len(trace["buys"]) == 3
        and all(b["status"] == "dry_run_would_buy" for b in trace["buys"])
        and not fake_mx.placed)


def test_driver_mx_api_error():
    today = "2026-12-10"
    fake_mx = FakeMX(quotes=DRIVER_QUOTES, enabled=False)

    def boom():
        raise RuntimeError("MX balance unavailable")

    fake_mx.mx_balance = boom
    clock = ah.SimClock(datetime(2026, 12, 10, 14, 31, tzinfo=hc.CST))
    deps = make_driver_deps(today, fake_mx, clock)
    rc = ah.run(today, live=True, deps=deps)
    chk("api-error: live run exits 1", rc == 1, f"rc={rc}")
    trace = load(os.path.join(OUT, "afternoon_mx_20261210.json"))
    chk("api-error: MX trace api_error, zero orders, stocks traced",
        trace["status"] == "api_error" and not fake_mx.placed
        and len(trace["stocks"]) == 10)


# ---------------------------------------------------------------------------
# 5. Monitors
# ---------------------------------------------------------------------------

_MON_N = [0]


def _mx_monitor_setup(buy_date="2026-12-07", available=100):
    _MON_N[0] += 1
    p = os.path.join(OUT, "mx_stop_state_20261208.json")
    if os.path.exists(p):
        os.remove(p)
    fake = FakeMX(positions=[{"code": "300001", "symbol": "300001.SZ", "name": "甲",
                              "qty": 100, "available": available,
                              "cost_price": 20.0, "cur_price": 20.0}],
                  orders=[{"order_id": "mx-buy-1", "code": "300001",
                           "symbol": "300001.SZ", "name": "甲", "side": "buy",
                           "status": 4, "qty": 100, "filled_qty": 100, "price": 20.0,
                           "fill_price": 20.0, "date": "2026-12-07",
                           "pending": False, "_raw": {}}],
                  quotes={"300001": 20.0}, id_prefix=f"mxmon{_MON_N[0]}")
    hc.upsert_level("mx", {"symbol": "300001.SZ", "code6": "300001", "name": "甲",
                           "buy_date": buy_date, "fill_price": 20.0, "fill_qty": 100,
                           "stop": 18.5, "target": 24.0, "stop_source": "uzi_ma10",
                           "target_source": "prior20h:uzi_candles_60d", "score": 72})
    return fake


def _run_mx_monitor(fake, price, open_px, hh=10, mm=0, check_only=False):
    now = datetime(2026, 12, 8, hh, mm, tzinfo=hc.CST)
    fake.quotes["300001"] = price
    argv = ["2026-12-08"] + (["--check-only"] if check_only else [])
    return watch_stops_mx.main(argv, now_override=now, mx=fake,
                               quotes_fn=lambda syms: {"300001": (price, open_px, 20.0)},
                               sleep_fn=lambda s: None)


def test_monitor_mx():
    fake = _mx_monitor_setup()
    _run_mx_monitor(fake, 18.4, 19.5)
    exits = [e for e in hc.load_exits("mx", "20261208") if e["code6"] == "300001"]
    chk("monitor MX: stop sell", len(fake.placed) == 1
        and exits[-1]["reason"] == "stop" and exits[-1]["pnl_gross"] is True)

    fake = _mx_monitor_setup()
    _run_mx_monitor(fake, 24.3, 23.0)
    exits = [e for e in hc.load_exits("mx", "20261208") if e["code6"] == "300001"]
    chk("monitor MX: target sell", exits[-1]["reason"] == "target")

    fake = _mx_monitor_setup()
    _run_mx_monitor(fake, 21.0, 20.5, hh=14, mm=56)
    exits = [e for e in hc.load_exits("mx", "20261208") if e["code6"] == "300001"]
    chk("monitor MX: 14:55 backstop", exits[-1]["reason"] == "close_exit_backstop")

    fake = _mx_monitor_setup(available=None)
    _run_mx_monitor(fake, 10.0, 10.0)
    chk("monitor MX: available unknown -> skip sell", not fake.placed)

    fake = _mx_monitor_setup(buy_date="2026-12-08", available=0)
    _run_mx_monitor(fake, 10.0, 10.0)
    chk("monitor MX: Day-0 not sold", not fake.placed)
    stop_list = load(os.path.join(OUT, "mx_stop_list.json"))
    chk("monitor MX: stop list carries target+buy_date",
        stop_list["items"] and stop_list["items"][0]["target"] == 24.0
        and stop_list["items"][0]["buy_date"] == "2026-12-08")


# ---------------------------------------------------------------------------
# 6. Review (subprocess with fixtures)
# ---------------------------------------------------------------------------

def _epoch(y, m, d, hh=14, mm=55):
    return int(datetime(y, m, d, hh, mm, tzinfo=hc.CST).timestamp())


def _mx_fixture():
    return {
        "balance": {"code": "200", "data": {
            "currencyUnit": 1000, "availBalance": 1000000000,
            "totalAssets": 1000000000, "totalPosValue": 0, "frozenMoney": 0,
            "initMoney": 1000000000, "accName": "模拟组合3576653",
            "calcTime": 1796607108}},
        "positions": {"code": "200", "data": {"posList": []}},
        "orders": {"code": "200", "data": {"orders": [
            {"id": "mx1", "type": 5, "status": 4, "dbStatus": 1,
             "time": _epoch(2026, 12, 7), "secCode": "300098", "secMkt": 0,
             "drt": 1, "priceDec": 2, "price": 2000, "count": 100,
             "tradeCount": 100, "tradePrice": 2000, "secName": "妙想旧仓"},
            {"id": "mx2", "type": 5, "status": 4, "dbStatus": 1,
             "time": _epoch(2026, 12, 8, 14, 50), "secCode": "300098", "secMkt": 0,
             "drt": 2, "priceDec": 2, "price": 2100, "count": 100,
             "tradeCount": 100, "tradePrice": 2100, "secName": "妙想旧仓"},
        ]}},
    }


def _bars_fixture():
    return {
        "300002": [["2026-12-08", 50.5, 51, 50, 50.8], ["2026-12-09", 51, 63, 50.5, 62]],
        "300003": [["2026-12-08", 10, 10.4, 9.9, 10.2], ["2026-12-09", 10.2, 10.8, 10.1, 10.5]],
        "300004": [["2026-12-08", 5, 5.2, 4.9, 5.1], ["2026-12-09", 5.1, 5.7, 5.0, 5.6]],
        "300005": [["2026-12-08", 11.6, 11.8, 11.2, 11.3], ["2026-12-09", 11, 11.4, 10.9, 11.2]],
        "300006": [["2026-12-08", 15.2, 15.6, 15.0, 15.4], ["2026-12-09", 15, 16, 12.5, 13]],
        "300009": [["2026-12-08", 8, 8.3, 7.9, 8.1], ["2026-12-09", 8.2, 9.1, 8.1, 9.0]],
        "300008": [["2026-12-08", 12, 12.4, 11.8, 12.0], ["2026-12-09", 12.1, 12.5, 11.5, 12.3]],
    }


def _run_review(date_str, env_extra):
    env = dict(os.environ)
    env.update(env_extra)
    return subprocess.run(["python3", os.path.join(BASE, "review.py"), date_str],
                          capture_output=True, text=True, env=env, timeout=300)


def test_review_hybrid():
    mx_fx = os.path.join(TMP, "mx_fixture.json")
    save(mx_fx, _mx_fixture())
    bars_fx = os.path.join(TMP, "bars_fixture.json")
    save(bars_fx, _bars_fixture())
    env = {"REVIEW_OUT_DIR": OUT, "REVIEW_TOP10_DIR": TOP10,
           "REVIEW_CACHE_DIR": CACHE,
           "REVIEW_BARS_FIXTURE": bars_fx, "MX_FIXTURE": mx_fx,
           "MX_QUOTES_FIXTURE": os.path.join(TMP, "mx_quotes.json")}
    save(env["MX_QUOTES_FIXTURE"], {})
    r = _run_review("2026-12-08", env)
    chk("review hybrid: exit 0", r.returncode == 0, r.stderr[-300:])
    text = open(os.path.join(OUT, "REVIEW_20261208.md"), encoding="utf-8").read()
    chk("review hybrid: sections present",
        all(s in text for s in ("## 今日卖出", "## 下午买入", "## 妙想模拟组合",
                                "## 胜率", "## 下午分数")))
    chk("review hybrid: Day-1 MX exit listed",
        "300098" in text)
    chk("review hybrid: afternoon buys with levels",
        "300007" in text and "止损 28.0" in text)
    ledger = open(os.path.join(OUT, "score_ledger.csv"), encoding="utf-8").read()
    rows1208 = [ln for ln in ledger.splitlines() if ln.startswith("2026-12-08,")]
    chk("review hybrid: ledger 9 scored rows (panel_failed excluded)",
        len(rows1208) == 9, f"{len(rows1208)} rows")
    state = load(os.path.join(OUT, "winrate_state.json"))
    shadows = [s for s in state["shadow"] if s.get("mode") == "hybrid"]
    chk("review hybrid: 6 skipped qualifiers shadow-tracked open",
        len(shadows) == 6 and all(s["status"] == "open" for s in shadows),
        str([(s["code"], s["status"]) for s in shadows]))
    chk("review hybrid: shadow carries stop/target",
        all(s.get("stop") and s.get("target") for s in shadows))

    # Next day: shadows settle under hybrid rules.
    r = _run_review("2026-12-09", env)
    chk("review hybrid day2: exit 0", r.returncode == 0, r.stderr[-300:])
    state = load(os.path.join(OUT, "winrate_state.json"))
    by_code = {s["code"]: s for s in state["shadow"] if s.get("mode") == "hybrid"}
    chk("review hybrid: shadow exits stop/target/close",
        by_code["300008"]["exit_reason"] == "close_exit"
        and by_code["300006"]["exit_reason"] == "stop"
        and by_code["300005"]["exit_reason"] == "close_exit"
        and by_code["300009"]["exit_reason"] == "target"
        and by_code["300003"]["exit_reason"] == "close_exit"
        and by_code["300004"]["exit_reason"] == "target",
        str({k: v["exit_reason"] for k, v in by_code.items()}))
    chk("review hybrid: shadow returns computed",
        abs(by_code["300008"]["return_pct"] - 2.5) < 0.01
        and abs(by_code["300006"]["return_pct"] + 16.12) < 0.01)
    text9 = open(os.path.join(OUT, "REVIEW_20261209.md"), encoding="utf-8").read()
    chk("review hybrid day2: win-rate block reports shadow closures",
        "已平仓 6 只" in text9)


def test_review_legacy_and_calendar():
    legacy_out = os.path.join(TMP, "review_legacy")
    os.makedirs(legacy_out, exist_ok=True)
    real_top10 = os.path.expanduser("~/workspace/uzi-swing-top10")
    real_cache = os.path.expanduser(
        "~/workspace/uzi-skill/skills/deep-analysis/scripts/.cache")
    mx_fx = os.path.join(TMP, "mx_fixture_empty.json")
    save(mx_fx, {"balance": {"code": "200", "data": {
                     "currencyUnit": 1000, "availBalance": 1000000000,
                     "totalAssets": 1000000000, "accName": "模拟组合3576653"}},
                 "positions": {"code": "200", "data": {"posList": []}},
                 "orders": {"code": "200", "data": {"orders": []}}})
    env = {"REVIEW_OUT_DIR": legacy_out, "REVIEW_TOP10_DIR": real_top10,
           "REVIEW_CACHE_DIR": real_cache,
           "MX_FIXTURE": mx_fx, "MX_OUT_DIR": legacy_out,
           "HYBRID_OUT_DIR": legacy_out}
    r = _run_review("2026-12-04", env)
    chk("review legacy: exit 0", r.returncode == 0, r.stderr[-300:])
    text = open(os.path.join(legacy_out, "REVIEW_20261204.md"), encoding="utf-8").read()
    chk("review legacy: swing sections intact",
        "## 傍晚分数" in text and "## 早上买卖" in text)
    ledger = open(os.path.join(legacy_out, "score_ledger.csv"), encoding="utf-8").read()
    rows = [ln for ln in ledger.splitlines() if ln.startswith("2026-12-04,")]
    chk("review legacy: ledger 10 rows for Dec 4", len(rows) == 10, f"{len(rows)}")

    r = _run_review("2026-12-05", env)
    chk("review: non-trading day silent",
        r.returncode == 0 and "NON_TRADING_DAY" in r.stdout)


def main():
    test_mx_parser()
    test_levels()
    test_screen()
    test_driver_live_sim()
    test_driver_dry_run()
    test_driver_mx_api_error()
    test_monitor_mx()
    test_review_hybrid()
    test_review_legacy_and_calendar()
    n_pass = sum(1 for _, ok, _ in CHECKS if ok)
    print(f"\n{n_pass}/{len(CHECKS)} checks passed")
    failed = [n for n, ok, _ in CHECKS if not ok]
    if failed:
        print("FAILED:", failed)
    return 0 if n_pass == len(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(main())
