"""Day-1 exit monitor for MX hybrid holdings (rebuilt 2026-12-07).

Mirrors watch_stops.py (GameTrader leg) for the MX simulated
portfolio: buy Day 0 afternoon, sell Day 1 via

  quote <= stop   -> market sell all available (reason=stop)
  quote >= target -> market sell all available (reason=target)
  time >= 14:55   -> market sell all available (reason=close_exit_backstop)

Levels come from hidden_files/mx_hybrid_levels.json (seeded by
afternoon_hybrid.py from UZI MA10 / prior-20-day high). Fallbacks:
afternoon_mx trace buys, then fill x0.85 / x1.25 (fallback_ratio,
logged loudly). Day-0 holdings are seeded but not actionable until
Day 1 (T+1). Unknown/absent available qty -> sell skipped, never
guessed. The stop-loss-watch-mx hook (300s poll, public Tencent
quotes, no credentials) wakes this script; the order path rechecks
fresh positions + a fresh quote before selling.

Usage:
  python3 ~/workspace/uzi-swing-top10/watch_stops_mx.py [--check-only] [YYYY-MM-DD]

Guards: calendar trading-day check; sessions 09:30-11:30/13:00-15:00
(live only); once per stock per day via mx_stop_state_YYYYMMDD.json
(filled blocks, pending re-checked via /orders, failed may retry);
--check-only writes only mx_stop_list.json, no orders/state/log.
Exit traces: hidden_files/exits_mx_YYYYMMDD.json + mx_stop_log_YYYYMMDD.md.
"""
from __future__ import annotations

import glob
import json
import os
import sys
import time
from datetime import date, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402
import mx_api  # noqa: E402
from mx_api import OUT_DIR, MxError  # noqa: E402

CST = hc.CST
SESSIONS = ((9, 30, 11, 30), (13, 0, 15, 0))
STOP_PCT = 0.85
TARGET_PCT = 1.25


def log_line(path, text):
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("# 妙想卖出日志 %s\n\n" % os.path.basename(path)[12:20])
    with open(path, "a", encoding="utf-8") as f:
        f.write(text + "\n")


def in_session(now):
    for sh, sm, eh, em in SESSIONS:
        if (sh, sm) <= (now.hour, now.minute) <= (eh, em):
            return True
    return False


def levels_from_traces(code6):
    for path in sorted(glob.glob(os.path.join(OUT_DIR, "afternoon_mx_2*.json")),
                       reverse=True):
        doc = hc.load_json(path, {}) or {}
        for b in doc.get("buys", []):
            if b.get("code") == code6 and b.get("stop") and b.get("target"):
                return {"stop": b["stop"], "target": b["target"],
                        "buy_date": doc.get("date"), "score": b.get("score"),
                        "stop_source": b.get("stop_source"),
                        "target_source": b.get("target_source"),
                        "fill_price": b.get("fill_price")}
    return None


def build_stops(positions, orders, today, mx=None):
    mx = mx or mx_api
    levels = hc.load_levels("mx")
    stops = []
    for p in positions:
        code6 = p.get("code")
        if not code6 or (p.get("qty") or 0) <= 0:
            continue
        info_date, info_fill = mx.buy_info_for(code6, orders, mx.load_state())
        fill_price = p.get("cost_price") or info_fill
        lv = levels.get(code6)
        if lv is None:
            lv = levels_from_traces(code6)
            if lv is not None:
                print(f"LEVELS-WARN {p.get('name')} {p['symbol']}: levels from afternoon trace")
        if lv is not None and lv.get("stop") and lv.get("target"):
            stop, target = lv["stop"], lv["target"]
            stop_source = lv.get("stop_source")
            target_source = lv.get("target_source")
            buy_date = lv.get("buy_date") or info_date
            fill_price = lv.get("fill_price") or fill_price
            score = lv.get("score")
        else:
            if not fill_price:
                print("SKIP %s %s: no fill/cost price and no stored levels"
                      % (p.get("name"), p["symbol"]))
                continue
            stop = round(fill_price * STOP_PCT, 2)
            target = round(fill_price * TARGET_PCT, 2)
            stop_source = target_source = "fallback_ratio"
            buy_date = info_date
            score = None
            print(f"LEVELS-WARN {p.get('name')} {p['symbol']}: no stored levels; "
                  f"fallback ratios stop {stop} target {target}")
        available = p.get("available")
        actionable = bool(available and buy_date and buy_date < today)
        stops.append({
            "symbol": p["symbol"], "code6": code6, "name": p.get("name"),
            "qty": p.get("qty", 0), "available": available,
            "fill": fill_price, "stop": stop, "target": target,
            "buy_date": buy_date, "score": score,
            "stop_source": stop_source, "target_source": target_source,
            "must_sell": bool((lv or {}).get("must_sell_tomorrow")),
            "actionable": actionable,
        })
    return stops


def resolve_pending_buys(positions, orders, today, now, mx=None,
                         write=True):
    """Next-open watch for unconfirmed buys (2026-12-21 fix 4).

    For each levels item with pending_buy: filled (order status 4 or
    position present) -> formal level with real fill date/price;
    void/cancelled (9/8, no position) -> marked resolved (kept for
    trace, pending_buy off), frozen-funds note; still pending ->
    alarm once per day, NO auto-cancel (needs Taro pre-approval).
    Returns list of alarm strings; appends to
    mx_pending_buy_log_YYYYMMDD.md when write."""
    mx = mx or mx_api
    levels = hc.load_levels("mx")
    alarms = []
    state_path = os.path.join(OUT_DIR, "mx_pending_buy_state.json")
    state = mx.load_json(state_path, {}) or {}
    pos_by_code = {p.get("code"): p for p in positions}
    ord_by_id = {str(o.get("order_id")): o for o in orders}
    for code6, lv in list(levels.items()):
        if not lv.get("pending_buy"):
            continue
        oids = [str(x) for x in (lv.get("order_ids")
                                 or [lv.get("order_id")]) if x]
        ords = [ord_by_id[i] for i in oids if i in ord_by_id]
        filled_ord = next((o for o in ords
                           if o.get("status") == mx.STATUS_FILLED), None)
        pos = pos_by_code.get(code6)
        name = lv.get("name") or code6
        if filled_ord is not None or (pos and (pos.get("qty") or 0) > 0):
            fill_px = ((filled_ord or {}).get("fill_price")
                       or lv.get("fill_price")
                       or (pos or {}).get("cost_price"))
            fill_qty = ((filled_ord or {}).get("filled_qty")
                        or lv.get("fill_qty") or (pos or {}).get("qty"))
            buy_date = (filled_ord or {}).get("date") or lv.get("buy_date")
            msg = (f"PENDING-BUY FILLED {name} {code6}: {fill_qty} sh @ "
                   f"{fill_px}, buy_date {buy_date}; formal level seeded, "
                   "stop/target watch active")
            alarms.append(msg)
            if write:
                new = {k: v for k, v in lv.items()
                       if k not in ("pending_buy", "pending_since",
                                    "quote", "shares", "confirm_outcome",
                                    "void_reason")}
                new.update({"buy_date": buy_date, "fill_price": fill_px,
                            "fill_qty": fill_qty,
                            "pending_buy_resolved": "filled",
                            "pending_buy_resolved_at": today})
                hc.upsert_level("mx", new)
        elif ords and all(o.get("status") in (mx.STATUS_REJECTED,
                                              mx.STATUS_CANCELLED)
                          for o in ords):
            sts = [o.get("status") for o in ords]
            msg = (f"PENDING-BUY VOID {name} {code6}: orders {oids} "
                   f"status {sts}, no position; fake level cleared "
                   "(kept as resolved trace), check frozen funds released")
            alarms.append(msg)
            if write:
                new = dict(lv)
                new.update({"pending_buy": False,
                            "pending_buy_resolved": "void",
                            "pending_buy_resolved_at": today,
                            "fill_price": None, "fill_qty": 0})
                hc.upsert_level("mx", new)
        else:
            key = oids[-1] if oids else code6
            if state.get(key) != today:
                msg = (f"PENDING-BUY STILL-PENDING {name} {code6}: orders "
                       f"{oids} not filled/void, position "
                       f"{'yes' if pos else 'no'}; ALARM only, no "
                       "auto-cancel (needs Taro approval)")
                alarms.append(msg)
                if write:
                    state[key] = today
                    mx.save_json(state_path, state)
    if alarms:
        for a in alarms:
            print(a)
        if write:
            log_path = os.path.join(
                OUT_DIR, "mx_pending_buy_log_%s.md" % today.replace("-", ""))
            for a in alarms:
                log_line(log_path, "- %s %s" % (now.strftime("%H:%M:%S"), a))
    return alarms


def decide(s, price, now):
    if not s["actionable"] or price is None:
        return None, None
    if s.get("must_sell"):
        # Yesterday's sell voided/unconfirmed after close: exit at the
        # first poll today regardless of stop/target (2026-12-14).
        return "must_sell", None
    if price <= s["stop"]:
        return "stop", s["stop"]
    if price >= s["target"]:
        return "target", s["target"]
    if (now.hour, now.minute) >= hc.CLOSE_EXIT_BACKSTOP:
        return "close_exit_backstop", None
    return None, None


def _reason_cn(reason):
    return {"stop": "止损", "target": "到目标价",
            "must_sell": "昨日卖单废单/未确认，今日优先卖出",
            "close_exit_backstop": "收盘前清仓（兜底）"}.get(reason, reason)


def main(argv=None, now_override=None, mx=None, quotes_fn=None, sleep_fn=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    check_only = "--check-only" in argv
    argv = [a for a in argv if a != "--check-only"]
    today = argv[0] if argv else date.today().isoformat()
    datestr = today.replace("-", "")
    mx = mx or mx_api
    quotes_fn = quotes_fn or hc.tencent_quotes
    sleep_fn = sleep_fn or time.sleep
    now = now_override or datetime.now(CST)
    if now_override is None and mx.FIXTURE is not None and os.environ.get("MX_TEST_NOW"):
        now = datetime.fromisoformat(os.environ["MX_TEST_NOW"]).replace(tzinfo=CST)
    os.makedirs(OUT_DIR, exist_ok=True)
    state_path = os.path.join(OUT_DIR, "mx_stop_state_%s.json" % datestr)
    log_path = os.path.join(OUT_DIR, "mx_stop_log_%s.md" % datestr)
    stop_list_path = os.path.join(OUT_DIR, "mx_stop_list.json")

    days = mx.load_calendar()
    if not mx.is_trading_day(today, days):
        print("NON_TRADING_DAY %s" % today)
        return 0
    if not check_only and not in_session(now):
        print("NOT_TRADING_HOURS %s" % now.strftime("%H:%M"))
        return 0

    try:
        positions = mx.mx_positions()["positions"]
        orders = mx.mx_orders()
    except MxError as e:
        print("MX_API_FAIL: %s" % e)
        return 1
    alarms = resolve_pending_buys(positions, orders, today, now, mx=mx,
                                  write=not check_only)
    if alarms and not check_only:
        try:
            positions = mx.mx_positions()["positions"]
            orders = mx.mx_orders()
        except MxError:
            pass
    stops = build_stops(positions, orders, today, mx=mx)
    mx.save_json(stop_list_path,
                 {"date": today, "updated_at": now.isoformat(), "items": stops})
    if not stops:
        print("NO_HOLDINGS %s" % today)
        return 0

    stop_state = mx.load_json(state_path, {}) or {}
    quotes = quotes_fn([s["symbol"] for s in stops])
    triggered = []
    for s in stops:
        if not s["actionable"]:
            print("SKIP %s %s: not actionable (buy_date %s, available %s)"
                  % (s["name"], s["symbol"], s["buy_date"], s["available"]))
            continue
        q = quotes.get(s["code6"])
        price = q[0] if q else None
        open_px = q[1] if q else None
        if price is None:
            print("SKIP %s %s: no quote" % (s["name"], s["symbol"]))
            continue
        reason, level = decide(s, price, now)
        status = "TRIGGER" if reason else "OK"
        print("%s %s %s: price %s stop %s target %s (fill %s, buy %s) available %s%s"
              % (status, s["name"], s["symbol"], price, s["stop"], s["target"],
                 s["fill"], s["buy_date"], s["available"],
                 f" reason={reason}" if reason else ""))
        if not reason:
            continue
        triggered.append((s, price, reason))
        if check_only:
            continue

        # Recheck: fresh positions (still held, available known > 0) and,
        # for level triggers, a fresh quote still breaching.
        try:
            fresh_positions = mx.mx_positions()["positions"]
        except MxError as e:
            print("FAILED %s %s: positions recheck failed: %s" % (s["name"], s["symbol"], e))
            log_line(log_path, "- %s %s %s：%s触发（现价 %s），持仓复核失败，下次检查再试。"
                     % (now.strftime("%H:%M:%S"), s["name"], s["symbol"],
                        _reason_cn(reason), price))
            continue
        fresh = next((p for p in fresh_positions if p["code"] == s["code6"]), None)
        if fresh is None or not fresh.get("available"):
            print("SKIP %s %s: no longer held / available unknown-or-0 on recheck"
                  % (s["name"], s["symbol"]))
            continue
        s["available"] = fresh["available"]
        if reason in ("stop", "target"):
            q2 = quotes_fn([s["symbol"]]).get(s["code6"])
            price2 = q2[0] if q2 else None
            still = (price2 is not None and
                     ((reason == "stop" and price2 <= s["stop"]) or
                      (reason == "target" and price2 >= s["target"])))
            if not still:
                print("SKIP %s %s: recheck quote %s no longer breaches %s"
                      % (s["name"], s["symbol"], price2, reason))
                continue
            price = price2
            open_px = q2[1] if q2 else open_px

        entry = stop_state.get(s["symbol"])
        if entry and entry.get("status") == mx.STATUS_FILLED:
            print("SKIP %s %s: already sold today (order %s)"
                  % (s["name"], s["symbol"], entry.get("order_id")))
            continue
        if entry and entry.get("order_id") is not None:
            try:
                cur = next((o for o in mx.mx_orders()
                            if str(o.get("order_id")) == str(entry["order_id"])), None)
                st = cur.get("status") if cur else None
            except MxError:
                st = None
            if st == mx.STATUS_FILLED:
                entry["status"] = mx.STATUS_FILLED
                mx.save_json(state_path, stop_state)
                print("SKIP %s %s: earlier order filled" % (s["name"], s["symbol"]))
                continue
            if st is not None and st not in mx.TERMINAL_STATUSES:
                print("SKIP %s %s: earlier order still pending (status %s)"
                      % (s["name"], s["symbol"], st))
                continue
            print("RETRY %s %s: earlier order status %s, submitting again"
                  % (s["name"], s["symbol"], st))

        # Submit + confirm fill + void retry (2026-12-14): resubmits
        # only after a confirmed void, max 2 retries, none at/after
        # 14:56:30; unconfirmed-after-close sets must_sell_tomorrow.
        _clock = {"t": now}

        def _now_fn():
            return _clock["t"] if now_override is not None else datetime.now(CST)

        def _sleep_fn(seconds):
            from datetime import timedelta as _td
            _clock["t"] = _clock["t"] + _td(seconds=seconds)
            sleep_fn(seconds)

        result = mx_api.sell_confirmed(
            mx, s["code6"], price, int(s["available"]),
            now_fn=_now_fn, sleep_fn=_sleep_fn,
            log_fn=lambda m: log_line(log_path, "- %s %s %s：%s"
                                      % (now.strftime("%H:%M:%S"), s["name"],
                                         s["symbol"], m)))
        order_id = result["order_id"]
        status = (mx.STATUS_FILLED if result["outcome"] == "filled"
                  else result["last_status"])
        fill_price = result["fill_price"]
        fill_qty = result["filled_qty"]
        filled = result["outcome"] == "filled"
        fp = fill_price if fill_price is not None else price
        fq = fill_qty
        gap = bool(open_px is not None and level is not None and
                   ((reason == "stop" and open_px <= level) or
                    (reason == "target" and open_px >= level)))
        slip = slip_pct = None
        if level:
            slip = round(fp - level, 4)
            slip_pct = round((fp / level - 1) * 100, 2)
        pnl = (round((fp - s["fill"]) * fq, 2)
               if s["fill"] and fq else None)  # gross (MX fees unobserved)
        stop_state[s["symbol"]] = {"order_id": order_id, "status": status,
                                   "time": now.isoformat(), "reason": reason,
                                   "level": level, "trigger_price": price,
                                   "qty": s["available"], "fill_price": fill_price,
                                   "fill_qty": fill_qty, "slippage": slip,
                                   "slippage_pct": slip_pct, "gap": gap,
                                   "confirm_outcome": result["outcome"],
                                   "order_ids": result["order_ids"],
                                   "attempts": result["attempts"],
                                   "void_reason": result["void_reason"],
                                   "must_sell_tomorrow": result["must_sell_tomorrow"]}
        mx.save_json(state_path, stop_state)
        hc.append_exit("mx", datestr, {
            "leg": "mx", "date": today, "symbol": s["symbol"], "code6": s["code6"],
            "name": s["name"], "buy_date": s["buy_date"],
            "entry_price": s["fill"], "exit_time_cst": now.strftime("%H:%M:%S"),
            "reason": reason, "level": level, "quote": price, "gap": gap,
            "order_id": order_id, "exit_price": fp, "exit_qty": fq,
            "status": "filled" if filled else status, "slippage": slip,
            "slippage_pct": slip_pct, "pnl": pnl, "pnl_gross": True,
            "confirm_outcome": result["outcome"],
            "order_ids": result["order_ids"], "attempts": result["attempts"],
            "void_reason": result["void_reason"],
            "must_sell_tomorrow": result["must_sell_tomorrow"]})
        state = mx.load_state()
        state["sells"].append({"code": s["code6"], "name": s["name"], "date": today,
                                "qty": s["available"], "est_price": price,
                                "order_id": order_id, "fill_price": fill_price,
                                "fill_qty": fill_qty, "level": level,
                                "trigger_price": price, "slippage": slip,
                                "slippage_pct": slip_pct,
                                "status": status, "reason": reason})
        mx.save_state(state)
        if filled:
            hc.drop_level("mx", s["code6"])
            msg = ("- %s %s %s：%s%s，现价 %s，市价卖出 %s 股，成交价 %s，"
                   "相对触发价滑点 %s（%s%%），毛盈亏 %.2f 元（未扣费），订单 %s。"
                   % (now.strftime("%H:%M:%S"), s["name"], s["symbol"],
                      _reason_cn(reason), "（跳空）" if gap else "", price,
                      fq, fp,
                      "%+.2f" % slip if slip is not None else "—",
                      "%+.2f" % slip_pct if slip_pct is not None else "—",
                      pnl or 0, order_id))
            print("SOLD %s %s %s shares @ %s reason=%s pnl %.2f order %s"
                  % (s["name"], s["symbol"], fq, fp, reason, pnl or 0, order_id))
        else:
            if result["must_sell_tomorrow"]:
                # Keep levels + flag: tomorrow's monitor sells at the
                # first poll (must_sell), stop/target/sweep unchanged.
                lv = dict(hc.load_levels("mx").get(s["code6"]) or {
                    "symbol": s["symbol"], "code6": s["code6"],
                    "name": s["name"], "buy_date": s["buy_date"],
                    "fill_price": s["fill"], "stop": s["stop"],
                    "target": s["target"], "score": s["score"],
                    "stop_source": s["stop_source"],
                    "target_source": s["target_source"]})
                lv["must_sell_tomorrow"] = True
                lv["must_sell_reason"] = result["outcome"]
                lv["must_sell_since"] = today
                hc.upsert_level("mx", lv)
            msg = ("- %s %s %s：%s触发，现价 %s，卖单确认结果 %s（尝试 %d 次，订单 %s，状态 %s，废单原因 %s），已成交 %s 股%s。"
                   % (now.strftime("%H:%M:%S"), s["name"], s["symbol"],
                      _reason_cn(reason), price, result["outcome"],
                      result["attempts"], result["order_ids"], status,
                      result["void_reason"] or "未知", fq,
                      "，已标记明日开盘优先卖" if result["must_sell_tomorrow"] else "，下次监控再试"))
            print("SELL-UNCONFIRMED %s %s outcome %s attempts %d orders %s must_sell_tomorrow %s"
                  % (s["name"], s["symbol"], result["outcome"],
                     result["attempts"], result["order_ids"],
                     result["must_sell_tomorrow"]))
        log_line(log_path, msg)

    print("DONE triggered=%d check_only=%s" % (len(triggered), check_only))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
