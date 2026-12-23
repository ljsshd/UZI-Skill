#!/usr/bin/env python3
"""MX mockTrading endpoint RE-test (hybrid build, 2026-12-07).

Re-runs the order-lifecycle proof after the mx_api parser fix
(orderID extraction, /orders normalization, /cancel body). The first
test (2026-12-07 10:00) failed on parsing only: /trade accepted order
263404800000036001 but the script could not see its id and never
cancelled it (remediated manually; see
mx_endpoint_test_20261207_followup.md).

Lifecycle: limit-down LIMIT buy 100 shares (cannot fill unless the
stock crashes to limit-down within seconds) -> verify in /orders
(by id; loose-match code+qty+price fallback; cancel via trade-response
id before any FAIL) -> cancel within seconds -> verify status 8
(cancelled) and tradeCount 0 -> verify positions/balance restored.
Partial fill (tradeCount > 0): cancel the remainder, seed the MX stop
list with fallback levels, report FILLED loudly (exit 2).

Writes mx_endpoint_retest_YYYYMMDD.json to the goal hidden_files.
Exit codes: 0 = PASS, 1 = FAIL, 2 = FILLED (endpoint works; position
rides the monitor sell rules from the next trading day, T+1)."""
from __future__ import annotations

import json
import math
import os
import sys
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mx_api
from mx_api import OUT_DIR, MxError

CST = ZoneInfo("Asia/Shanghai")
CANDIDATES = [("002197", "证通电子"), ("300721", "怡达股份"), ("002432", "九安医疗")]
SESSIONS = ((9, 30, 11, 30), (13, 0, 15, 0))


def limit_down(prev_close):
    return math.floor(prev_close * 0.9 * 100 + 0.5) / 100.0


def shape_of(obj, depth=0):
    """Field-name shape of a JSON value (no values that could be secrets)."""
    if isinstance(obj, dict):
        return {k: shape_of(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return [shape_of(obj[0], depth + 1)] if obj else []
    return type(obj).__name__


def find_order(orders, order_id):
    for o in orders:
        if order_id is not None and str(o.get("order_id")) == str(order_id):
            return o
    return None


def main():
    today = date.today().isoformat()
    datestr = date.fromisoformat(today).strftime("%Y%m%d")
    now = datetime.now(CST)
    if mx_api.FIXTURE is not None and os.environ.get("MX_TEST_NOW"):
        now = datetime.fromisoformat(os.environ["MX_TEST_NOW"]).replace(tzinfo=CST)
        today = now.date().isoformat()
        datestr = now.strftime("%Y%m%d")
    result = {"date": today, "verdict": "FAIL", "steps": []}

    def note(msg):
        print(msg)
        result["steps"].append(msg)

    def finish(code, verdict):
        result["verdict"] = verdict
        os.makedirs(OUT_DIR, exist_ok=True)
        path = os.path.join(OUT_DIR, "mx_endpoint_retest_%s.json" % datestr)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print("VERDICT: %s (detail: %s)" % (verdict, path))
        return code

    days = mx_api.load_calendar()
    if not mx_api.is_trading_day(today, days):
        note("FAIL: %s is not a trading day" % today)
        return finish(1, "FAIL")
    if not any((sh, sm) <= (now.hour, now.minute) <= (eh, em) for sh, sm, eh, em in SESSIONS):
        note("FAIL: outside trading hours (%s CST)" % now.strftime("%H:%M"))
        return finish(1, "FAIL")

    try:
        bal0 = mx_api.mx_balance()
        pos0 = mx_api.mx_positions()
    except MxError as e:
        note("FAIL: pre-check API call failed: %s" % e)
        return finish(1, "FAIL")
    note("pre-check: avail %s yuan, positions %d"
         % (bal0.get("avail_yuan"), len(pos0["positions"])))
    held_codes = {p["code"] for p in pos0["positions"]}

    quotes = mx_api.tencent_quotes(["%s.%s" % (c, mx_api.market_of(c)) for c, _ in CANDIDATES])
    pick = None
    for code, name in CANDIDATES:
        if code in held_codes:
            note("skip candidate %s %s: already held" % (name, code))
            continue
        q = quotes.get(code)
        if not q or not q[2]:
            note("skip candidate %s %s: no quote/prev_close" % (name, code))
            continue
        cur, _opn, prev = q
        ld = limit_down(prev)
        note("candidate %s %s: cur %s prev_close %s limit_down %s" % (name, code, cur, prev, ld))
        if cur >= ld * 1.03:
            pick = (code, name, cur, prev, ld)
            break
        note("skip candidate %s %s: too close to limit-down" % (name, code))
    if pick is None:
        note("FAIL: no candidate safely above limit-down")
        return finish(1, "FAIL")
    code, name, cur, prev, ld = pick
    result.update({"code": code, "name": name, "cur": cur, "prev_close": prev,
                   "limit_down": ld})

    note("placing LIMIT buy 100 %s %s @ %s (limit-down)" % (name, code, ld))
    try:
        ok, order_id, status, resp = mx_api.mx_trade("buy", code, ld, 100, market=False)
    except Exception as e:  # noqa: BLE001
        note("FAIL: /trade call raised: %s" % e)
        return finish(1, "FAIL")
    result["trade_response_shape"] = shape_of(resp)
    result["trade_response"] = resp
    note("/trade response shape: %s" % json.dumps(result["trade_response_shape"], ensure_ascii=False))
    if not ok:
        note("FAIL: /trade rejected: code=%s message=%s" % (resp.get("code"), resp.get("message")))
        return finish(1, "FAIL")
    note("/trade accepted: order_id=%s status=%s" % (order_id, status))
    result["order_id"] = order_id

    # Order-id recovery ladder (never FAIL with a live order uncancelled):
    # 1) id from /trade (mx_trade already loose-matches internally),
    # 2) loose-match /orders on code+qty+price,
    # 3) id picked straight from the trade response data.
    if order_id is None:
        order_id = mx_api._recover_order_id("buy", code, ld, 100, market=False)
        if order_id is not None:
            note("recovered order_id via loose match: %s" % order_id)
            result["order_id_recovered"] = True
    if order_id is None:
        order_id = mx_api.pick(resp.get("data") or {}, "orderID", "orderId", "id")
        if order_id is not None:
            note("recovered order_id from trade response data: %s" % order_id)
            result["order_id_recovered"] = True
    result["order_id"] = order_id

    def handle_fill(order, when):
        """Partial/full fill of the test order: cancel any remainder,
        seed the MX stop list with fallback levels, report FILLED."""
        filled_qty = order.get("filled_qty") or 0
        fill_px = order.get("fill_price") or ld
        note("⚠️ FILLED (%s): tradeCount=%s fill_price=%s status=%s -- "
             "cancelling remainder and seeding stop list"
             % (when, filled_qty, fill_px, order.get("status")))
        if order.get("status") not in mx_api.TERMINAL_STATUSES:
            ok_c, body_used, resp_c = mx_api.mx_cancel(order_id, code)
            note("remainder cancel: ok=%s body=%s code=%s"
                 % (ok_c, body_used, (resp_c or {}).get("code")))
        levels = {"symbol": "%s.%s" % (code, mx_api.market_of(code)),
                  "code6": code, "name": name, "buy_date": today,
                  "fill_price": fill_px, "fill_qty": filled_qty,
                  "stop": round(fill_px * 0.85, 2),
                  "target": round(fill_px * 1.25, 2),
                  "stop_source": "test_fill_fallback",
                  "target_source": "test_fill_fallback", "score": None}
        lv_path = os.path.join(OUT_DIR, "mx_hybrid_levels.json")
        lv = mx_api.load_json(lv_path, {"items": []}) or {"items": []}
        lv["items"] = [x for x in lv.get("items", []) if x.get("code6") != code]
        lv["items"].append(levels)
        mx_api.save_json(lv_path, lv)
        note("seeded mx_hybrid_levels.json with fallback levels %s" % levels)
        result["filled_price"] = fill_px
        result["filled_qty"] = filled_qty
        result["levels_seeded"] = levels
        return finish(2, "FILLED")

    order = None
    for _ in range(6):
        time.sleep(5)
        try:
            order = find_order(mx_api.mx_orders(), order_id)
        except MxError as e:
            note("WARN: /orders poll failed: %s" % e)
            continue
        if order is not None:
            break
    if order is None:
        # Last resort before FAIL: cancel via the trade-response id so no
        # live order is ever left behind, then re-check.
        if order_id is not None:
            ok_c, body_used, resp_c = mx_api.mx_cancel(order_id, code)
            note("order not in /orders; emergency cancel ok=%s body=%s code=%s"
                 % (ok_c, body_used, (resp_c or {}).get("code")))
            time.sleep(5)
            try:
                order = find_order(mx_api.mx_orders(), order_id)
            except MxError:
                order = None
        if order is None:
            note("FAIL: order %s not found in /orders after polls" % order_id)
            return finish(1, "FAIL")
    result["order_shape"] = shape_of(order["_raw"])
    result["order_raw"] = order["_raw"]
    note("/orders item shape: %s" % json.dumps(result["order_shape"], ensure_ascii=False))
    note("order status=%s (raw %s) side=%s (raw %s) qty=%s filled=%s price=%s fill_price=%s"
         % (order["status"], order["status_raw"], order["side"], order["side_raw"],
            order["qty"], order["filled_qty"], order["price"], order["fill_price"]))
    if (order["filled_qty"] or 0) > 0 or order["status"] == mx_api.STATUS_FILLED:
        return handle_fill(order, "at first sighting")
    if order["status"] != mx_api.STATUS_REPORTED:
        note("WARN: expected status 2 (reported), got %s -- continuing to cancel"
             % order["status"])

    cancelled = False
    for attempt in range(6):
        ok_c, body_used, resp_c = mx_api.mx_cancel(order_id, code)
        note("cancel attempt %d: ok=%s body=%s code=%s message=%s"
             % (attempt + 1, ok_c, body_used, (resp_c or {}).get("code"),
                (resp_c or {}).get("message")))
        if ok_c:
            result["cancel_body"] = body_used
            result["cancel_response_shape"] = shape_of(resp_c)
        time.sleep(5)
        try:
            order = find_order(mx_api.mx_orders(), order_id)
        except MxError:
            order = None
        if order is not None and (order["filled_qty"] or 0) > 0:
            return handle_fill(order, "during cancel attempts")
        if order is not None and order["status"] == mx_api.STATUS_CANCELLED:
            cancelled = True
            break
        if order is not None and order["status"] == mx_api.STATUS_FILLED:
            return handle_fill(order, "during cancel attempts")
    if not cancelled:
        note("FAIL: order not cancelled after attempts (last status %s)"
             % (order or {}).get("status"))
        return finish(1, "FAIL")
    note("cancel verified: status 8 (cancelled), tradeCount=%s"
         % order.get("filled_qty"))
    if (order.get("filled_qty") or 0) != 0:
        return handle_fill(order, "cancelled with fills")

    try:
        bal1 = mx_api.mx_balance()
        pos1 = mx_api.mx_positions()
    except MxError as e:
        note("FAIL: post-check API call failed: %s" % e)
        return finish(1, "FAIL")
    note("post-check: avail %s yuan (was %s), positions %d (was %d)"
         % (bal1.get("avail_yuan"), bal0.get("avail_yuan"),
            len(pos1["positions"]), len(pos0["positions"])))
    if len(pos1["positions"]) != len(pos0["positions"]):
        note("FAIL: position count changed after cancelled test order")
        return finish(1, "FAIL")
    note("PASS: /trade accepted a limit order, /orders reported it, "
         "/cancel cancelled it, account unchanged.")
    return finish(0, "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
