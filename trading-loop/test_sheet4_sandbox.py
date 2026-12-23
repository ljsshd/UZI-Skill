"""Sandbox tests for sheet 4 (2026-12-17): 2-way concurrent scoring,
weight-shadow record, hot-list top-2 shadow. Fakes only, /tmp only.

  python3 test_sheet4_sandbox.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from datetime import datetime

TMP = "/tmp/sheet4_sandbox"
if os.path.isdir(TMP):
    shutil.rmtree(TMP)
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
os.environ.pop("UZI_SCORE_WORKERS", None)

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402
import afternoon_hybrid as ah  # noqa: E402
import hot_shadow as hs  # noqa: E402

ah.BASE = TOP10
CHECKS = []


def chk(name, cond, detail=""):
    CHECKS.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def test_workers_env():
    chk("workers: default 2", ah.score_workers_from_env() == 2)
    os.environ["UZI_SCORE_WORKERS"] = "1"
    chk("workers: env 1 = sequential rollback", ah.score_workers_from_env() == 1)
    os.environ["UZI_SCORE_WORKERS"] = "10"
    chk("workers: clamped to 3 (never straight to 10)",
        ah.score_workers_from_env() == 3)
    os.environ["UZI_SCORE_WORKERS"] = "junk"
    chk("workers: junk env -> 2", ah.score_workers_from_env() == 2)
    os.environ.pop("UZI_SCORE_WORKERS", None)
    chk("workers: Deps explicit 1", ah.Deps(score_workers=1).score_workers == 1)


def test_weight_shadow():
    votes = [{"investor_id": "zhang_mz", "score": 80},
             {"investor_id": "sun_ge", "score": 60},
             {"investor_id": "lynch", "score": 40},
             {"investor_id": "livermore", "score": 50},
             {"investor_id": "gann", "score": None}]
    ws = ah.weight_shadow(votes)
    # (1.5*140 + 0.5*40 + 1*50) / (1.5*2 + 0.5 + 1) = 280/4.5 = 62.2
    chk("weight_shadow: reweighted mean", ws["shadow_score"] == 62.2, str(ws))
    chk("weight_shadow: group means/n",
        ws["group_means"] == {"youzi": 70.0, "fundamental": 40.0, "other": 50.0}
        and ws["group_n"] == {"youzi": 2, "fundamental": 1, "other": 1})
    chk("weight_shadow: empty votes -> None",
        ah.weight_shadow([])["shadow_score"] is None)


class FakeMXMin:
    def mx_hybrid_enabled(self):
        return False

    def mx_balance(self):
        return {"avail_yuan": 1000000, "total_yuan": 1000000}

    MX_CAP = 20000.0

    def mx_positions(self):
        return {"positions": [], "pos_value_yuan": 0}

    def buy_info_for(self, code, orders=None, state=None):
        return None, None

    def load_state(self):
        return {"buys": [], "sells": []}

    def spent_yuan(self, positions):
        return 0.0, "cost"

    def mx_orders(self):
        return []


def test_concurrent_scoring():
    today = "2026-12-08"  # trading day in calendar fixture
    barrier = threading.Barrier(2)
    overlapped = []

    def uzi_runner(ticker, code):
        # Both lanes must be inside the runner at once or barrier breaks.
        try:
            barrier.wait(timeout=5)
            overlapped.append(code)
        except threading.BrokenBarrierError:
            pass
        time.sleep(0.05)
        return {"rc": 0, "seconds": 0.05, "rate_limited": code == "300002"}

    def extract_fn(code, market, day):
        return {"code": code, "market": market, "ticker": f"{code}.{market}",
                "score": 70, "verdict": None, "bulls": 1, "bears": 0,
                "coverage": 90, "panel_price": 10.0, "ma10": 9.0,
                "ma20": 8.5,
                "battle_plan": {"entry": 9.2, "stop": 8.5, "target": 12.5,
                                "source": "panel"},
                "data_gaps": [], "source_stats": None,
                "votes": [{"investor_id": "zhang_mz", "score": 80}],
                "candles_60d": None, "panel_ok": True}

    top10 = [{"code": f"30000{i}", "name": f"票{i}", "market": "SZ",
              "gain_1430": 0.05, "is_st": False} for i in (1, 2)]
    clock = ah.SimClock(datetime(2026, 12, 8, 14, 31, tzinfo=hc.CST))
    deps = ah.Deps(
        clock=clock, score_workers=2,
        quotes_fn=lambda syms: {s.split(".")[0]: (10.0, 10.0, 9.5)
                                for s in syms},
        uzi_runner=uzi_runner,
        screen_fn=lambda t: {"date": t, "stages": {}, "top10": top10},
        seed_fn=lambda: {}, mx=FakeMXMin(), extract_fn=extract_fn)
    # MX sweep/buy paths touch mx_api helpers; keep MX disabled + empty.
    rc = ah.run(today, live=False, deps=deps)
    chk("concurrent: run completes dry", rc == 0, f"rc={rc}")
    chk("concurrent: both lanes overlapped", sorted(overlapped) ==
        ["300001", "300002"], str(overlapped))
    trace = load(os.path.join(OUT, "afternoon_mx_20261208.json"))
    chk("concurrent: trace rank order + workers flag",
        [s["code"] for s in trace["stocks"]] == ["300001", "300002"]
        and all(s["score_workers"] == 2 for s in trace["stocks"])
        and trace["timing"]["score_workers"] == 2)
    chk("concurrent: rate_limited traced per stock",
        trace["stocks"][1]["rate_limited"] is True
        and trace["timing"]["rate_limited_count"] == 1)
    chk("concurrent: weight_shadow in trace, official score untouched",
        trace["stocks"][0]["weight_shadow"]["shadow_score"] == 80.0
        and trace["stocks"][0]["score"] == 70)
    chk("concurrent: no buys in dry-run trace",
        all(b["status"] == "dry_run_would_buy" for b in trace["buys"]))


def fake_bars_factory():
    days = hc.load_calendar()
    prior = hc.trading_days_before("2026-12-08", days, 20)
    bars = {d: {"date": d, "open": 10.0, "high": 11.0, "low": 9.5,
                "close": 10.0} for d in prior}
    bars["2026-12-09"] = {"date": "2026-12-09", "open": 10.2, "high": 11.5,
                          "low": 9.8, "close": 11.2}
    return lambda code, a, b: {d: r for d, r in bars.items() if a <= d <= b}


def test_hot_shadow():
    bars_fn = fake_bars_factory()
    rc = hs.run("2026-12-08",
                rank_fn=lambda: [{"rank": 1, "code": "600001", "market": "SH"},
                                 {"rank": 2, "code": "000002", "market": "SZ"}],
                quotes_fn=lambda es: [dict(e, name="热票", entry_price=10.0,
                                           prev_close=9.5) for e in es],
                bars_fn=bars_fn)
    chk("hot: run ok", rc == 0)
    doc = load(os.path.join(OUT, "hot_shadow_20261208.json"))
    e = doc["entries"][0]
    chk("hot: levels from original rule (stop MA10=10->bp 8.5? ma10 not < price)",
        e["stop"] == 8.5 and e["target"] == 11.0, str(e))
    chk("hot: pending + md written",
        e["status"] == "pending"
        and os.path.exists(os.path.join(OUT, "hot_shadow_20261208.md")))
    # next day: high 11.5 >= target 11.0, low 9.8 > stop -> target exit +10%
    hs.run("2026-12-09",
           rank_fn=lambda: [{"rank": 1, "code": "600003", "market": "SH"}],
           quotes_fn=lambda es: [dict(x, name="新热", entry_price=20.0,
                                      prev_close=19.0) for x in es],
           bars_fn=bars_fn)
    ledger = load(os.path.join(OUT, "hot_shadow_ledger.json"))
    settled = [x for x in ledger["entries"] if x["date"] == "2026-12-08"]
    chk("hot: settled next day at target +10%",
        all(x["status"] == "settled" and x["exit_reason"] == "target"
            and x["hypothetical_return_pct"] == 10.0 for x in settled),
        str(settled))
    # fetch failure: traced, not fabricated
    def boom():
        raise RuntimeError("emappdata down")
    hs.run("2026-12-10", rank_fn=boom, bars_fn=bars_fn)
    doc = load(os.path.join(OUT, "hot_shadow_20261210.json"))
    chk("hot: fetch error traced, zero fabricated entries",
        doc["fetch_error"] and doc["entries"] == [])


def main():
    test_workers_env()
    test_weight_shadow()
    test_concurrent_scoring()
    test_hot_shadow()
    n = sum(1 for _, ok in CHECKS if ok)
    print(f"\n{n}/{len(CHECKS)} checks passed")
    return 0 if n == len(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(main())
