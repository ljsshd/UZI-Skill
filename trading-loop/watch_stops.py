"""RETIRED 2026-12-22 -- GameTrader leg removed by Taro ("GameTrader去掉，
不用了"); MX monitor is watch_stops_mx.py. Kept for reference/history
only. Do not wire to cron/hook; main() refuses to run.

Day-1 exit monitor for GameTrader hybrid holdings (rebuilt 2026-12-07).

Hybrid loop: buy Day 0 afternoon, sell Day 1. This monitor owns the
Day-1 exits between polls (the stop-loss-watch hook wakes it every
300s in trading hours when a quote breaches a level or 14:55 arrives):

  quote <= stop   -> market sell all available (reason=stop)
  quote >= target -> market sell all available (reason=target)
  time >= 14:55   -> market sell all available (reason=close_exit_backstop;
                     the driver's 14:50 sweep is primary, this is the net)
  gaps are caught by the first poll (sell at market; slippage vs the
  level is recorded; gap=true when the open already crossed the level).

Levels come from the hybrid levels store (hidden_files/hybrid_levels.json,
seeded by afternoon_hybrid.py from UZI MA10 / prior-20-day high).
Fallbacks, in order: afternoon trace buys, then fill x0.85 / x1.25
(marked fallback_ratio, logged loudly). Day-0 holdings (bought today)
are seeded into the stop list but are NOT actionable until Day 1
(T+1); older unsold remainders stay actionable until flat.

Usage:
  python3 ~/workspace/uzi-swing-top10/watch_stops.py [--date YYYY-MM-DD] [--check-only]

Guards:
  - Trading-day check via local calendar FIRST (an API outage must
    never read as a non-trading day), then gt_me() retry+validate.
    Persistent GT failure -> API_ERROR + exit 1, stop list left as-is.
  - Outside sessions (09:30-11:30, 13:00-15:00 CST) live mode exits 0
    silently; --check-only skips the hours gate (seeding/testing).
  - Once per stock per day: stop_state_YYYYMMDD.json (filled blocks,
    pending re-checked via /orders?requestId=, failed may retry).
  - --check-only: rebuild stop_list.json from holdings + stored
    levels, print what would trigger, place NO orders, write no
    state/log/exit records.
Exit traces: hidden_files/exits_YYYYMMDD.json + stop_log_YYYYMMDD.md.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402

OUT_DIR = hc.OUT_DIR
CST = hc.CST
SESSIONS = ((9, 30, 11, 30), (13, 0, 15, 0))
STOP_PCT = 0.85
TARGET_PCT = 1.25


def log_line(path, text):
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("# 卖出日志 %s\n\n" % os.path.basename(path)[9:17])
    with open(path, "a", encoding="utf-8") as f:
        f.write(text + "\n")


def in_session(now):
    for sh, sm, eh, em in SESSIONS:
        if (sh, sm) <= (now.hour, now.minute) <= (eh, em):
            return True
    return False


def levels_from_traces(code6):
    """Fallback level lookup: most recent afternoon trace buy."""
    import glob

    for path in sorted(glob.glob(os.path.join(OUT_DIR, "afternoon_2*.json")), reverse=True):
        doc = hc.load_json(path, {}) or {}
        for b in doc.get("buys", []):
            if b.get("code") == code6 and b.get("stop") and b.get("target"):
                return {"stop": b["stop"], "target": b["target"],
                        "buy_date": doc.get("date"), "score": b.get("score"),
                        "stop_source": b.get("stop_source"),
                        "target_source": b.get("target_source"),
                        "fill_price": b.get("fill_price")}
    return None


def build_stops(me, today):
    """Stop-list items from holdings + levels store (fallbacks noted)."""
    levels = hc.load_levels("gt")
    fills = hc.gt_fills_by_symbol(me)
    stops = []
    for h in me.get("holdings", []) or []:
        sym = h.get("symbol", "")
        code6 = sym.split(".")[0]
        fill_order = fills.get(sym)
        fp, _ = hc.order_fill(fill_order)
        fill_price = fp or h.get("averageCost")
        lv = levels.get(code6)
        if lv is None:
            lv = levels_from_traces(code6)
            if lv is not None:
                print(f"LEVELS-WARN {h.get('name')} {sym}: levels from afternoon trace")
        if lv is not None and lv.get("stop") and lv.get("target"):
            stop, target = lv["stop"], lv["target"]
            stop_source = lv.get("stop_source")
            target_source = lv.get("target_source")
            buy_date = lv.get("buy_date") or hc.gt_buy_date(fill_order)
            fill_price = lv.get("fill_price") or fill_price
            score = lv.get("score")
        else:
            if not fill_price:
                print(f"SKIP {h.get('name')} {sym}: no fill price and no stored levels")
                continue
            stop = round(fill_price * STOP_PCT, 2)
            target = round(fill_price * TARGET_PCT, 2)
            stop_source = target_source = "fallback_ratio"
            buy_date = hc.gt_buy_date(fill_order)
            score = None
            print(f"LEVELS-WARN {h.get('name')} {sym}: no stored levels; "
                  f"fallback ratios stop {stop} target {target}")
        available = h.get("available", 0) or 0
        actionable = bool(available > 0 and buy_date and buy_date < today)
        stops.append({
            "symbol": sym, "code6": code6, "name": h.get("name"),
            "qty": h.get("quantity", 0), "available": available,
            "fill": fill_price, "stop": stop, "target": target,
            "buy_date": buy_date, "score": score,
            "stop_source": stop_source, "target_source": target_source,
            "actionable": actionable,
        })
    return stops


def decide(s, price, now):
    """(reason, level) for an actionable holding, else (None, None)."""
    if not s["actionable"] or price is None:
        return None, None
    if price <= s["stop"]:
        return "stop", s["stop"]
    if price >= s["target"]:
        return "target", s["target"]
    if (now.hour, now.minute) >= hc.CLOSE_EXIT_BACKSTOP:
        return "close_exit_backstop", None
    return None, None


def _reason_cn(reason):
    return {"stop": "止损", "target": "到目标价",
            "close_exit_backstop": "收盘前清仓（兜底）"}.get(reason, reason)


def main(argv=None, now_override=None, gt_me_fn=None, place_fn=None,
         ticker_fn=None, sleep_fn=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    check_only = "--check-only" in argv
    argv = [a for a in argv if a != "--check-only"]
    today = argv[0] if argv else date.today().isoformat()
    datestr = today.replace("-", "")
    now = now_override or datetime.now(CST)
    gt_me_fn = gt_me_fn or hc.gt_me
    place_fn = place_fn or hc.gt_place_order
    sleep_fn = sleep_fn or time.sleep
    if ticker_fn is None:
        def ticker_fn(sym):
            sleep_fn(1.2)
            tk = hc.gt("ticker", sym)["items"][0]
            return tk.get("price"), tk.get("open")
    os.makedirs(OUT_DIR, exist_ok=True)
    state_path = os.path.join(OUT_DIR, "stop_state_%s.json" % datestr)
    log_path = os.path.join(OUT_DIR, "stop_log_%s.md" % datestr)
    stop_list_path = os.path.join(OUT_DIR, "stop_list.json")

    days = hc.load_calendar()
    if not hc.is_trading_day(today, days):
        print("NON_TRADING_DAY %s" % today)
        return 0
    if not check_only and not in_session(now):
        print("NOT_TRADING_HOURS %s" % now.strftime("%H:%M"))
        return 0
    try:
        me = gt_me_fn()
    except RuntimeError as e:
        print("API_ERROR %s: %s (stop list left unchanged)" % (today, e))
        return 1

    stops = build_stops(me, today)
    hc.save_json(stop_list_path,
                 {"date": today, "updated_at": now.isoformat(), "items": stops})
    if not stops:
        print("NO_HOLDINGS %s" % today)
        return 0

    state = hc.load_json(state_path, {}) or {}
    triggered = []
    for s in stops:
        if not s["actionable"]:
            print("SKIP %s %s: not actionable (buy_date %s, available %s)"
                  % (s["name"], s["symbol"], s["buy_date"], s["available"]))
            continue
        try:
            price, open_px = ticker_fn(s["symbol"])
        except Exception as e:  # noqa: BLE001
            print("SKIP %s %s: ticker failed: %s" % (s["name"], s["symbol"], e))
            continue
        if price is None:
            print("SKIP %s %s: no price" % (s["name"], s["symbol"]))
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

        entry = state.get(s["symbol"])
        if entry and entry.get("status") == "filled":
            print("SKIP %s %s: already sold today (order %s)"
                  % (s["name"], s["symbol"], entry.get("order_id")))
            continue
        if entry and entry.get("status") == "pending" and entry.get("request_id"):
            try:
                prev = hc.gt("orders", "requestId=" + entry["request_id"])
                items = prev.get("items", [])
                st = items[0].get("status") if items else None
            except Exception:  # noqa: BLE001
                st = None
            if st == "filled":
                entry["status"] = "filled"
                hc.save_json(state_path, state)
                print("SKIP %s %s: earlier order filled" % (s["name"], s["symbol"]))
                continue
            if st == "pending":
                print("SKIP %s %s: earlier order still pending" % (s["name"], s["symbol"]))
                continue
            print("RETRY %s %s: earlier order %s, submitting again"
                  % (s["name"], s["symbol"], st))

        req_id = hc.new_request_id("hybexit", s["code6"], datestr)
        body = {"symbol": s["symbol"], "side": "sell", "type": "market",
                "quantity": int(s["available"]), "requestId": req_id}
        ok, order, note = place_fn(body, True,
                                   f"{reason} sell {s['name']} {s['symbol']}")
        if not ok:
            print("FAILED %s %s: %s" % (s["name"], s["symbol"], note))
            log_line(log_path, "- %s %s %s：%s触发（现价 %s），下单失败 %s，下次检查再试。"
                     % (now.strftime("%H:%M:%S"), s["name"], s["symbol"],
                        _reason_cn(reason), price, note))
            continue
        st = order.get("status", "submitted")
        fill_px, fill_qty = hc.order_fill(order)
        if st != "filled" and req_id:
            # Confirm fill before recording (2026-12-14, mirroring the
            # MX sell-confirmation fix; poll only, never resubmit --
            # GT requestId idempotency is unverified and the API is
            # currently faulting, so this path is code-level only).
            for _ in range(6):
                sleep_fn(5)
                try:
                    prev = hc.gt("orders", "requestId=" + req_id)
                    items = prev.get("items", [])
                except Exception:  # noqa: BLE001
                    break
                if not items:
                    continue
                st = items[0].get("status") or st
                fp2, fq2 = hc.order_fill(items[0])
                if fp2 is not None:
                    fill_px = fp2
                if fq2:
                    fill_qty = fq2
                if st in ("filled", "cancelled", "rejected", "failed"):
                    break
            print("CONFIRM %s %s: sell order status %s after poll"
                  % (s["name"], s["symbol"], st))
        fill_px = fill_px if fill_px is not None else price
        fill_qty = fill_qty if fill_qty is not None else s["available"]
        gap = bool(open_px is not None and level is not None and
                   ((reason == "stop" and open_px <= level) or
                    (reason == "target" and open_px >= level)))
        slip = slip_pct = None
        if level:
            slip = round(fill_px - level, 4)
            slip_pct = round((fill_px / level - 1) * 100, 2)
        pnl = round((fill_px - s["fill"]) * fill_qty
                    - hc.sell_fees_est(fill_px * fill_qty), 2) if s["fill"] else None
        state[s["symbol"]] = {"request_id": req_id, "order_id": order.get("id"),
                              "status": st, "time": now.isoformat(),
                              "reason": reason, "level": level,
                              "trigger_price": price, "fill_price": fill_px,
                              "fill_qty": fill_qty, "slippage": slip,
                              "slippage_pct": slip_pct, "gap": gap}
        hc.save_json(state_path, state)
        hc.append_exit("gt", datestr, {
            "leg": "gt", "date": today, "symbol": s["symbol"], "code6": s["code6"],
            "name": s["name"], "buy_date": s["buy_date"],
            "entry_price": s["fill"], "exit_time_cst": now.strftime("%H:%M:%S"),
            "reason": reason, "level": level, "quote": price, "gap": gap,
            "order_id": order.get("id"), "exit_price": fill_px,
            "exit_qty": fill_qty, "status": st, "slippage": slip,
            "slippage_pct": slip_pct, "pnl": pnl})
        if st == "filled":
            hc.drop_level("gt", s["code6"])
            msg = ("- %s %s %s：%s%s，现价 %s，市价卖出 %s 股，成交价 %s，"
                   "相对触发价滑点 %s（%s%%），盈亏 %.2f 元，订单 %s。"
                   % (now.strftime("%H:%M:%S"), s["name"], s["symbol"],
                      _reason_cn(reason), "（跳空）" if gap else "", price,
                      fill_qty, fill_px,
                      "%+.2f" % slip if slip is not None else "—",
                      "%+.2f" % slip_pct if slip_pct is not None else "—",
                      pnl or 0, order.get("id")))
            print("SOLD %s %s %s shares @ %s reason=%s pnl %.2f order %s"
                  % (s["name"], s["symbol"], fill_qty, fill_px, reason,
                     pnl or 0, order.get("id")))
        else:
            msg = ("- %s %s %s：%s触发，现价 %s，市价卖单已提交 %s 股，状态 %s，订单 %s，等待成交确认。"
                   % (now.strftime("%H:%M:%S"), s["name"], s["symbol"],
                      _reason_cn(reason), price, s["available"], st, order.get("id")))
            print("SUBMITTED %s %s %s shares status %s order %s"
                  % (s["name"], s["symbol"], s["available"], st, order.get("id")))
        log_line(log_path, msg)

    print("DONE triggered=%d check_only=%s" % (len(triggered), check_only))
    return 0


if __name__ == "__main__":
    print("RETIRED 2026-12-22: GameTrader leg removed; use watch_stops_mx.py")
    raise SystemExit(2)
