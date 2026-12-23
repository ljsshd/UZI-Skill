"""Sandbox tests for MX sell confirmation + void retry (2026-12-14).

Mock MX only: zero live orders. Covers filled-confirm, void->retry,
unrecoverable void, pending->cancel->resubmit, cancel-unconfirmed
conservative stop, no retry at/after 14:56:30, after-close void ->
must_sell_tomorrow, retry cap, plus watch_stops_mx integration
(void then retry fills; must_sell flag triggers next-day priority).

Run: python3 test_sell_confirm_sandbox.py
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
from datetime import datetime, timedelta

TMP = "/tmp/sell_confirm_sandbox"
if os.path.isdir(TMP):
    shutil.rmtree(TMP)
OUT = os.path.join(TMP, "out")
TOP10 = os.path.join(TMP, "top10")
for d in (OUT, TOP10, os.path.join(TOP10, "backtest_cache/daily")):
    os.makedirs(d, exist_ok=True)
shutil.copy(os.path.expanduser(
    "~/workspace/uzi-swing-top10/backtest_cache/calendar.json"),
    os.path.join(TOP10, "backtest_cache/calendar.json"))
os.environ["HYBRID_OUT_DIR"] = OUT
os.environ["HYBRID_TOP10_DIR"] = TOP10
os.environ["MX_OUT_DIR"] = OUT
os.environ["MX_TOP10_DIR"] = TOP10

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402
import mx_api  # noqa: E402
import watch_stops_mx  # noqa: E402

CHECKS = []


def chk(name, cond, detail=""):
    CHECKS.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


class Clock:
    def __init__(self, start):
        self.t = start

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += timedelta(seconds=seconds)


def at(h, m, s=0):
    return datetime(2026, 12, 15, h, m, s, tzinfo=hc.CST)


class ScriptedMX:
    """Each submitted order follows a script: list of statuses returned
    by successive mx_orders() polls for that order (last repeats).
    scripts: list per attempt of (status_list, filled_qty, fill_price,
    raw_reason). cancel_mode: 'ok' (order -> 8), 'fail', 'ignore'
    (cancel accepted but order stays pending)."""
    STATUS_REPORTED = 2
    STATUS_FILLED = 4
    STATUS_CANCELLED = 8
    STATUS_REJECTED = 9
    TERMINAL_STATUSES = {4, 8, 9}
    FIXTURE = None

    def __init__(self, scripts, cancel_mode="ok", positions=None):
        self.scripts = scripts
        self.cancel_mode = cancel_mode
        self.positions = positions or []
        self.orders = []
        self.placed = []
        self.cancelled = []
        self._polls = {}
        self._state = {"buys": [], "sells": []}

    def load_calendar(self):
        return hc.load_calendar()

    def is_trading_day(self, today, days):
        return hc.is_trading_day(today, days)

    def mx_positions(self):
        return {"positions": copy.deepcopy(self.positions)}

    def mx_orders(self):
        out = []
        for o in self.orders:
            o = copy.deepcopy(o)
            idx = self._polls.get(o["order_id"], 0)
            self._polls[o["order_id"]] = idx + 1
            script = self.scripts[o["_attempt"] - 1]
            statuses, fq, fp, reason = script
            if o.get("_cancelled") and self.cancel_mode == "ok":
                o["status"] = 8
            else:
                o["status"] = statuses[min(idx, len(statuses) - 1)]
            if o["status"] == 4:
                o["filled_qty"] = fq
                o["fill_price"] = fp
            elif o["status"] in (8, 9):
                o["filled_qty"] = 0
                o["_raw"] = {"rmsg": reason} if reason else {}
            out.append(o)
        return out

    def mx_trade(self, side, code6, price, qty, market):
        attempt = len(self.placed) + 1
        oid = "fake-%d" % attempt
        order = {"order_id": oid, "code": code6, "symbol": hc.symbol_of(code6),
                 "name": code6, "side": side, "status": 2, "qty": qty,
                 "filled_qty": 0, "price": price, "fill_price": None,
                 "date": "2026-12-15", "pending": True, "_raw": {},
                 "_attempt": attempt}
        self.orders.append(order)
        self.placed.append(order)
        return True, oid, None, {"code": 200}

    def mx_cancel(self, order_id, code6=None):
        self.cancelled.append(order_id)
        if self.cancel_mode == "fail":
            return False, None, {"message": "cancel failed"}
        for o in self.orders:
            if o["order_id"] == order_id:
                o["_cancelled"] = True
        return True, {}, {"code": 200}

    def buy_info_for(self, code, orders=None, state=None):
        return "2026-12-14", 7.77

    def load_state(self):
        return self._state

    def save_state(self, state):
        self._state = state

    def load_json(self, path, default=None):
        return hc.load_json(path, default)

    def save_json(self, path, obj):
        hc.save_json(path, obj)


def run(scripts, start, cancel_mode="ok", qty=700):
    clock = Clock(start)
    mx = ScriptedMX(scripts, cancel_mode=cancel_mode)
    res = mx_api.sell_confirmed(mx, "601339", 8.14, qty,
                                now_fn=clock.now, sleep_fn=clock.sleep)
    return res, mx, clock


# 1. Filled confirmation (pending once, then filled)
res, mx, _ = run([([2, 4], 700, 8.15, None)], at(14, 50))
chk("filled confirmed", res["outcome"] == "filled" and res["filled_qty"] == 700
    and res["fill_price"] == 8.15 and res["attempts"] == 1, str(res["outcome"]))

# 2. Void then retry succeeds; resubmit only after confirmed void
res, mx, _ = run([([2, 9], 0, None, "价格偏离"), ([4], 700, 8.10, None)], at(14, 50))
chk("void then retry filled", res["outcome"] == "filled" and res["attempts"] == 2
    and len(mx.placed) == 2 and res["void_reason"] == "价格偏离")

# 3. Unrecoverable void reason stops immediately
res, mx, _ = run([([9], 0, None, "可用数量不足"), ([4], 700, 8.10, None)], at(14, 50))
chk("unrecoverable void stops", res["outcome"] == "rejected_unrecoverable"
    and len(mx.placed) == 1 and res["must_sell_tomorrow"])

# 4. Pending >30s -> cancel confirmed -> resubmit remainder filled
res, mx, _ = run([([2], 0, None, None), ([4], 700, 8.12, None)], at(14, 50))
chk("pending timeout cancel+resubmit", res["outcome"] == "filled"
    and mx.cancelled == ["fake-1"] and len(mx.placed) == 2)

# 5. Cancel unconfirmed -> conservative stop, no resubmit
res, mx, _ = run([([2], 0, None, None), ([4], 700, 8.12, None)],
                 at(14, 50), cancel_mode="ignore")
chk("cancel unconfirmed no blind resubmit",
    res["outcome"] == "pending_unconfirmed" and len(mx.placed) == 1)

# 6. Void confirmed at/after 14:56:30 -> no retry, must-sell marker
res, mx, clock = run([([2] * 12 + [9], 0, None, "未知"),
                      ([4], 700, 8.10, None)], at(14, 56, 0))
chk("no retry after 14:56:30", len(mx.placed) == 1
    and res["outcome"] == "retries_exhausted" and res["must_sell_tomorrow"],
    "clock=%s" % clock.now().strftime("%H:%M:%S"))

# 7. After-close void (submitted 14:56:24 like the incident, void
#    confirmed after 15:00) -> must_sell_tomorrow, no retry
res, mx, clock = run([([2] * 80 + [9], 0, None, None),
                      ([4], 700, 8.10, None)], at(14, 56, 24))
chk("after-close void marks must-sell", len(mx.placed) == 1
    and res["must_sell_tomorrow"] and res["filled_qty"] == 0,
    "clock=%s outcome=%s" % (clock.now().strftime("%H:%M:%S"), res["outcome"]))

# 8. Retry cap: void x3 -> stop after 1 + 2 retries
res, mx, _ = run([([9], 0, None, "x")] * 5, at(10, 0))
chk("retry cap 2", len(mx.placed) == 3
    and res["outcome"] == "retries_exhausted")

# 9. Integration: watch_stops_mx must_sell flag -> sells at first poll
#    regardless of stop/target; void+retry inside monitor fills.
hc.upsert_level("mx", {"symbol": "601339.SH", "code6": "601339",
                       "name": "百隆东方", "buy_date": "2026-12-11",
                       "fill_price": 7.77, "stop": 7.21, "target": 8.16,
                       "score": 69.8, "must_sell_tomorrow": True,
                       "must_sell_reason": "retries_exhausted",
                       "must_sell_since": "2026-12-14"})
pos = [{"code": "601339", "symbol": "601339.SH", "name": "百隆东方",
        "qty": 700, "available": 700, "cost_price": 7.778,
        "cur_price": 7.90}]
mx = ScriptedMX([([9], 0, None, "价格偏离"), ([4], 700, 7.91, None)],
                positions=pos)
clock = Clock(at(9, 35))
rc = watch_stops_mx.main(["2026-12-15"], now_override=at(9, 35), mx=mx,
                         quotes_fn=lambda syms: {"601339": (7.90, 7.85, 8.14)},
                         sleep_fn=clock.sleep)
chk("monitor must_sell priority + void retry fills",
    rc == 0 and len(mx.placed) == 2
    and "601339" not in hc.load_levels("mx"))
exits = hc.load_exits("mx", "20261215")
chk("exit trace recorded", len(exits) == 1
    and exits[0]["status"] == "filled"
    and exits[0]["confirm_outcome"] == "filled"
    and exits[0]["attempts"] == 2, json.dumps(exits, ensure_ascii=False)[:200])

# 10. Integration: unconfirmed after close writes must_sell flag,
#     levels preserved (stop 7.21 / target 8.16 untouched)
hc.upsert_level("mx", {"symbol": "601339.SH", "code6": "601339",
                       "name": "百隆东方", "buy_date": "2026-12-11",
                       "fill_price": 7.77, "stop": 7.21, "target": 8.16,
                       "score": 69.8})
mx = ScriptedMX([([2] * 80 + [9], 0, None, None)], positions=pos)
clock = Clock(at(14, 56, 24))
rc = watch_stops_mx.main(["2026-12-16"], now_override=at(14, 56, 24), mx=mx,
                         quotes_fn=lambda syms: {"601339": (8.14, 7.90, 8.14)},
                         sleep_fn=clock.sleep)
lv = hc.load_levels("mx").get("601339") or {}
chk("after-close void writes must_sell flag, levels intact",
    rc == 0 and lv.get("must_sell_tomorrow") is True
    and lv.get("stop") == 7.21 and lv.get("target") == 8.16
    and len(mx.placed) == 1, json.dumps(lv, ensure_ascii=False))

failed = [n for n, ok in CHECKS if not ok]
print("\n%d/%d passed" % (len(CHECKS) - len(failed), len(CHECKS)))
raise SystemExit(1 if failed else 0)
