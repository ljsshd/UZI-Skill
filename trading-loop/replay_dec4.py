"""Dec 4 replay for the hybrid build verification (2026-12-07).

1. Fetch Dec 4 daily bars for the Dec 4 top 10 (cache ends Dec 3).
2. Screen replay: reconstruct gainers from the Dec 4 funnel, minute
   bars from backtest_cache/minute_live/20261204, closes from the
   daily cache -> screen_intraday.run_screen("2026-12-04") must
   reproduce the Dec 4 top 10.
3. Driver replay (dry-run, skip-UZI extraction from the real Dec 4
   panel cache): levels per stock must match hand-computed MA10 /
   prior-20-day-high values from daily bars; 0 qualifiers expected
   (Dec 4 max score 63.4).

Run: uzi-venv/bin/python replay_dec4.py
Traces land in /tmp/hybrid_replay (real hidden_files untouched).
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, time as dtime

os.environ["HYBRID_OUT_DIR"] = "/tmp/hybrid_replay"
os.makedirs("/tmp/hybrid_replay", exist_ok=True)

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402
import screen_intraday  # noqa: E402
import afternoon_hybrid as ah  # noqa: E402

TODAY = "2026-12-04"
DAYS = hc.load_calendar()


def main():
    screen_doc = hc.load_json(os.path.join(BASE, "screen_20261204.json"))
    top10 = screen_doc["top10"]
    codes = [t["code"] for t in top10]
    print(f"Dec 4 top10: {codes}")

    # 1. Fetch Dec 4 daily bars (append to cache).
    for code in codes:
        bars = hc.daily_bars(code, "2026-11-01", TODAY)
        assert TODAY in bars, f"{code}: Dec 4 bar still missing after fetch"
    print("Daily bars through 2026-12-04 present for all 10")

    # 2. Screen replay. Gainers = every funnel code that entered the
    # gainers stage (stage != "band"); trade price = Dec 4 daily close
    # (reproduces the after-close screen_live exactly); minute bars
    # from the Dec 4 minute cache (rows format). Fetch Dec 4 daily
    # bars for ALL candidates first (cache ends Dec 3).
    funnel = screen_doc["funnel"]
    cand = {f["code"]: f["name"] for f in funnel if f["stage"] != "band"}
    minute_dir = os.path.join(BASE, "backtest_cache/minute_live/20261204")
    prev = hc.prev_trading_day(TODAY, DAYS)
    # Serial fetch (threaded akshare daily fetches segfault here).
    for cd in cand:
        hc.daily_bars(cd, "2026-11-25", TODAY)
    print(f"Fetched Dec 4 daily bars for {len(cand)} candidates")

    def minute_fn(code, today, datestr, refresh=False):
        doc = hc.load_json(os.path.join(minute_dir, f"{code}.json"), {}) or {}
        return {str(r["day"]): float(r["close"]) for r in doc.get("rows") or []}

    gainers = []
    for code, name in cand.items():
        bars = hc.load_daily(code)
        trade = (bars.get(TODAY) or {}).get("close")
        settle = (bars.get(prev) or {}).get("close")
        if trade is None or settle is None:
            continue
        gainers.append({"code": code, "name": name, "trade": trade,
                        "settlement": settle,
                        "changepercent": (trade / settle - 1) * 100,
                        "market": hc.market_of(code),
                        "is_st": "ST" in name.upper()})

    def gainers_fn(band_rejects=None):
        return gainers

    doc = screen_intraday.run_screen(
        TODAY, gainers_fn=gainers_fn, minute_fn=minute_fn,
        close_fn=hc.daily_closes, sleep_fn=lambda s: None, days=DAYS)
    replay_codes = [t["code"] for t in doc["top10"]]
    print(f"Screen replay stages: {doc['stages']}")
    print(f"Original Dec 4 stages: {screen_doc['stages']}")
    print(f"Screen replay top10: {replay_codes}")
    print(f"Original Dec 4 top10: {codes}")
    assert replay_codes == codes, "screen replay top10 mismatch"
    # Stages must match exactly except gainers/no_daily_data: a code
    # whose Dec 3 close is unfetchable today (600180 *ST瑞茂) drops
    # out of the reconstruction one stage earlier than in the
    # original live screen (which had Sina settlement). Every other
    # stage count and the full validated set must be identical.
    for k in ("pass_ab", "minute_failed", "validated", "no_1430_bar",
              "fail_ma5", "fail_gain1430"):
        assert doc["stages"][k] == screen_doc["stages"][k], f"stage {k} mismatch"
    missing = sorted(set(cand) - {f["code"] for f in doc["funnel"]})
    print(f"Reconstruction-excluded codes (daily bars unfetchable): {missing}")
    assert doc["stages"]["gainers_3_9.9"] == screen_doc["stages"]["gainers_3_9.9"] - len(missing)
    print("SCREEN REPLAY MATCH (stages + top10, modulo unfetchable-bar codes)")

    # 3. Driver replay (dry-run; extraction from real Dec 4 panel cache).
    quotes = {t["code"]: t["buy_price_1430"] for t in top10}
    me = {"session": {"date": TODAY}, "cash": 9291.02, "availableCash": 9291.02,
          "marketValue": 0, "equity": 9291.02, "holdings": [], "orders": []}
    clock = ah.SimClock(datetime.combine(
        datetime.fromisoformat(TODAY).date(), dtime(14, 31), tzinfo=hc.CST))

    class ReplayMX:
        def mx_hybrid_enabled(self):
            return False

        def mx_balance(self):
            return {"avail_yuan": 1000000.0, "total_yuan": 1000000.0}

        def mx_positions(self):
            return {"positions": []}

        def mx_orders(self):
            return []

        def buy_info_for(self, code, orders=None, state=None):
            return None

        def spent_yuan(self, positions):
            return 0.0, "cost"

    deps = ah.Deps(clock=clock, gt_me_fn=lambda: me,
                   gt_place_fn=lambda body, live, label: (False, None, "dry-run"),
                   quotes_fn=lambda syms: {s.split(".")[0]: (quotes[s.split(".")[0]],) * 3
                                           for s in syms},
                   screen_fn=lambda t: screen_doc,
                   seed_fn=lambda: None, mx=ReplayMX())
    rc = ah.run(TODAY, live=False, deps=deps, skip_uzi=True)
    assert rc == 0, f"driver replay rc={rc}"
    trace = hc.load_json("/tmp/hybrid_replay/afternoon_20261204.json")
    assert trace["buys"] == [], f"expected 0 buys, got {trace['buys']}"
    print("DRIVER REPLAY: 0 buys (no Dec 4 stock scored >65) as expected")

    # 4. Hand-verify levels from daily bars.
    print("\nLevels table (driver vs hand-computed from daily bars):")
    print(f"{'code':8} {'name':10} {'score':>5} {'price':>8} {'MA10':>8} {'stop':>8} "
          f"{'stop_src':16} {'p20H':>8} {'target':>8} target_src")
    want20 = hc.trading_days_before(TODAY, DAYS, 20)
    ok_all = True
    for s in trace["stocks"]:
        code = s["code"]
        bars = hc.load_daily(code)
        closes = [bars[d]["close"] for d in sorted(bars) if d <= TODAY]
        ma10_hand = round(sum(closes[-10:]) / 10, 3) if len(closes) >= 10 else None
        ma20_hand = round(sum(closes[-20:]) / 20, 3) if len(closes) >= 20 else None
        p20h_hand = max(bars[d]["high"] for d in want20 if d in bars)
        price = s["panel_price"]
        bp = s["battle_plan"]
        # Expected levels under the approved rules. Stop expectation
        # uses UZI's own ma10/ma20 (the design anchor); the raw-close
        # MA10 is a cross-check (UZI's kline feed differs from raw
        # Sina closes by <=0.06 on 688629 -- verified source diff).
        ma10_uzi, ma20_uzi = s.get("ma10"), s.get("ma20")
        if ma10_uzi is not None and ma10_uzi < price:
            exp_stop, exp_ss = round(ma10_uzi, 2), "uzi_ma10"
        elif ma20_uzi is not None and ma20_uzi < price:
            exp_stop, exp_ss = round(ma20_uzi, 2), "uzi_ma20"
        else:
            exp_stop, exp_ss = bp["stop"], "battle_plan_stop"
        ma10_close = (ma10_hand is not None and ma10_uzi is not None
                      and abs(ma10_hand - ma10_uzi) <= max(0.02, price * 0.001))
        if p20h_hand > price:
            exp_tgt = round(p20h_hand, 2)
            exp_ts = "prior20h"
            if bp["target"] is not None and exp_tgt > bp["target"]:
                exp_tgt, exp_ts = bp["target"], "battle_plan_target_cap"
        else:
            exp_tgt, exp_ts = bp["target"], "battle_plan_target"
        stop_ok = abs((s["stop"] or 0) - exp_stop) <= 0.02 and s["stop_source"] == exp_ss
        tgt_ok = abs((s["target"] or 0) - exp_tgt) <= 0.02 and (
            s["target_source"].startswith(exp_ts))
        ok_all = ok_all and stop_ok and tgt_ok and ma10_close
        print(f"{code:8} {s['name']:10} {s['score']:>5} {price:>8} "
              f"{ma10_hand:>8} {s['stop']:>8} {s['stop_source']:16} "
              f"{p20h_hand:>8} {s['target']:>8} {s['target_source']}"
              f"  {'OK' if stop_ok and tgt_ok else 'MISMATCH exp stop=%s/%s tgt=%s/%s' % (exp_stop, exp_ss, exp_tgt, exp_ts)}")
    print("\nLEVELS MATCH" if ok_all else "\nLEVELS MISMATCH -- investigate")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
