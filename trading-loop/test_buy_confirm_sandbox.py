"""Sandbox tests for MX buy confirmation + pending_buy (2026-12-21).

Mock MX only: zero live orders. Covers buy filled, void->retry,
pending>30s cancel-confirmed->resubmit, cancel-unconfirmed stop,
no retry >=14:56:30, pending_buy flag, and next-open resolution
(filled/void/still-pending alarm-once, no auto-cancel).

Run: python3 test_buy_confirm_sandbox.py
"""
from __future__ import annotations

import copy
import os
import shutil
import sys
from datetime import datetime, timedelta

TMP = "/tmp/buy_confirm_sandbox"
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
    return datetime(2026, 12, 21, h, m, s, tzinfo=hc.CST)


class ScriptedMX:
    STATUS_REPORTED = 2
    STATUS_FILLED = 4
    STATUS_CANCELLED = 8
    STATUS_REJECTED = 9
    TERMINAL_STATUSES = {4, 8, 9}
    FIXTURE = None

    def __init__(self, scripts, cancel_mode="ok"):
        self.scripts = scripts
        self.cancel_mode = cancel_mode
        self.orders = []
        self.placed = []
        self.cancelled = []
        self._polls = {}

    def mx_orders(self):
        out = []
        for o in self.orders:
            o = copy.deepcopy(o)
            idx = self._polls.get(o["order_id"], 0)
            self._polls[o["order_id"]] = idx + 1
            statuses, fq, fp, reason = self.scripts[o["_attempt"] - 1]
            if o.get("_cancelled") and self.cancel_mode == "ok":
                o["status"] = 8
            else:
                o["status"] = statuses[min(idx, len(statuses) - 1)]
            if o["status"] == 4:
                o["filled_qty"], o["fill_price"] = fq, fp
            elif o["status"] in (8, 9):
                o["filled_qty"] = 0
                o["_raw"] = {"rmsg": reason} if reason else {}
            out.append(o)
        return out

    def mx_trade(self, side, code6, price, qty, market):
        attempt = len(self.placed) + 1
        oid = "fake-%d" % attempt
        order = {"order_id": oid, "code": code6,
                 "symbol": hc.symbol_of(code6), "name": code6,
                 "side": side, "status": 2, "qty": qty, "filled_qty": 0,
                 "price": price, "fill_price": None, "date": "2026-12-21",
                 "pending": True, "_raw": {}, "_attempt": attempt}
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

    def load_json(self, path, default=None):
        return hc.load_json(path, default)

    def save_json(self, path, obj):
        hc.save_json(path, obj)


def run(scripts, start, cancel_mode="ok", qty=200):
    clock = Clock(start)
    mx = ScriptedMX(scripts, cancel_mode=cancel_mode)
    res = mx_api.buy_confirmed(mx, "603608", 24.61, qty,
                               now_fn=clock.now, sleep_fn=clock.sleep)
    return res, mx, clock


res, mx, _ = run([([2, 4], 200, 24.63, None)], at(14, 53, 40))
chk("buy filled confirmed", res["outcome"] == "filled"
    and res["filled_qty"] == 200 and res["fill_price"] == 24.63
    and not res["pending_buy"] and mx.placed[0]["side"] == "buy")

res, mx, _ = run([([9], 0, None, "价格偏离"), ([4], 200, 24.65, None)],
                 at(14, 53))
chk("void then retry filled", res["outcome"] == "filled"
    and res["attempts"] == 2 and len(mx.placed) == 2)

res, mx, _ = run([([2], 0, None, None), ([4], 200, 24.66, None)],
                 at(14, 53))
chk("pending>30s cancel-confirmed resubmit", res["outcome"] == "filled"
    and mx.cancelled == ["fake-1"] and len(mx.placed) == 2)

res, mx, _ = run([([2], 0, None, None), ([4], 200, 24.66, None)],
                 at(14, 53), cancel_mode="ignore")
chk("cancel unconfirmed: no resubmit, pending_buy",
    res["outcome"] == "pending_unconfirmed" and len(mx.placed) == 1
    and res["pending_buy"] and res["fill_price"] is None)

res, mx, clock = run([([2] * 12 + [9], 0, None, "未知"),
                      ([4], 200, 24.66, None)], at(14, 56, 0))
chk("no retry at/after 14:56:30", len(mx.placed) == 1
    and res["pending_buy"], clock.now().strftime("%H:%M:%S"))

res, mx, _ = run([([9], 0, None, "资金不足"), ([4], 200, 24.66, None)],
                 at(14, 53))
chk("unrecoverable buy void stops", res["outcome"] == "rejected_unrecoverable"
    and len(mx.placed) == 1 and res["pending_buy"])

# Next-open resolution
def seed_pending():
    hc.upsert_level("mx", {
        "symbol": "603608.SH", "code6": "603608", "name": "天创股份",
        "buy_date": "2026-12-21", "pending_buy": True,
        "pending_since": "2026-12-21", "quote": 24.61, "shares": 200,
        "fill_price": None, "fill_qty": 0, "stop": 21.89, "target": 25.78,
        "score": 66.3, "order_id": "263544800000053620",
        "order_ids": ["263544800000053620"]})


now22 = datetime(2026, 12, 22, 9, 31, tzinfo=hc.CST)
seed_pending()
orders = [{"order_id": "263544800000053620", "code": "603608",
           "status": 4, "filled_qty": 200, "fill_price": 24.70,
           "date": "2026-12-22"}]
pos = [{"code": "603608", "symbol": "603608.SH", "name": "天创股份",
        "qty": 200, "available": 0, "cost_price": 24.70}]
alarms = watch_stops_mx.resolve_pending_buys(pos, orders, "2026-12-22",
                                             now22, mx=ScriptedMX([]))
lv = hc.load_levels("mx")["603608"]
chk("next-open filled -> formal level real date/price",
    alarms and "FILLED" in alarms[0] and not lv.get("pending_buy")
    and lv["buy_date"] == "2026-12-22" and lv["fill_price"] == 24.70)

seed_pending()
orders = [{"order_id": "263544800000053620", "code": "603608",
           "status": 9, "filled_qty": 0, "fill_price": None,
           "date": "2026-12-21"}]
alarms = watch_stops_mx.resolve_pending_buys([], orders, "2026-12-22",
                                             now22, mx=ScriptedMX([]))
lv = hc.load_levels("mx")["603608"]
chk("next-open void -> resolved trace kept, no fake fill",
    alarms and "VOID" in alarms[0] and lv["pending_buy"] is False
    and lv["pending_buy_resolved"] == "void" and lv["fill_price"] is None)

seed_pending()
orders = [{"order_id": "263544800000053620", "code": "603608",
           "status": 2, "filled_qty": 0, "fill_price": None,
           "date": "2026-12-21"}]
fake = ScriptedMX([])
a1 = watch_stops_mx.resolve_pending_buys([], orders, "2026-12-22",
                                         now22, mx=fake)
a2 = watch_stops_mx.resolve_pending_buys([], orders, "2026-12-22",
                                         now22, mx=fake)
lv = hc.load_levels("mx")["603608"]
chk("still pending: alarm once/day, no auto-cancel, stays pending",
    len(a1) == 1 and "STILL-PENDING" in a1[0] and a2 == []
    and fake.cancelled == [] and lv["pending_buy"] is True)
chk("pending alarm log written", os.path.exists(
    os.path.join(OUT, "mx_pending_buy_log_20261222.md")))

failed = [n for n, ok in CHECKS if not ok]
print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} passed")
sys.exit(1 if failed else 0)
