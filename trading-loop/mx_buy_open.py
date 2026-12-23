#!/usr/bin/env python3
"""RETIRED 2026-12-07 -- replaced by afternoon_hybrid.py (hybrid loop;
MX leg lives in the driver's buy_phase_mx/sweep_mx). Morning runs no
longer execute; kept for reference/history only. Do not wire to cron.

Morning buy/sell for the MX （妙想） simulated-portfolio leg (09:31, Mon-Fri).

Usage:
  python3 ~/workspace/uzi-swing-top10/mx_buy_open.py [YYYY-MM-DD] [--live] [--dry-run]

  Default is DRY-RUN: prints what it would do, places NO /trade calls.
  --live places real orders on the MX simulator. Taro chose direct real
  orders over shadow mode on 2026-12-06 (endpoint test Mon 2026-12-07
  10:00 gates the first live buys Tue 2026-12-08 09:31).

Design (mirrors the GameTrader leg in buy_open.py):
  - Same evening_YYYYMMDD.json candidates (score > 65), same gates
    (coverage >= 85 and present, ST excluded), score order, max 3 MX
    holdings (per-side cap), unaffordable -> skip (option A).
  - Sizing base is CNY 20,000 (Taro's self-set cap on the 1,000,000
    simulator account), via lib.a_share_swing.position_for_score with
    equity=20000 (65-79 -> 30% single cap, >=80 -> 40%). Cumulative
    spend (open positions' cost + new buys incl. fee estimate) must
    stay <= 20,000.
  - Sell rules mirror GameTrader: T+2 morning sell (open >= fill x1.03
    -> market sell all available), stop = fill x0.85 (watch_stops_mx.py
    monitor), target = fill x1.25 (review flags), time stop flagged in
    review.
  - Trading-day check: calendar-primary (backtest_cache/calendar.json;
    MX balance carries no session date -- calcTime is logged as a
    sanity signal only). Non-trading day -> silent exit 0.
  - Stop list seeded pre-trade and after buys (watch_stops_mx.py
    --check-only); live buys wait for fills to appear in /positions
    before the post-buy seed.
  - Live mode writes morning_mx_YYYYMMDD.json/.md + updates
    mx_positions_state.json in the goal hidden_files. Dry-run writes
    nothing and makes no /trade calls.

Safety: orders are placed ONLY with --live. Market buys/sells only.
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mx_api
from mx_api import (MAX_HOLDINGS, MIN_COVERAGE, MIN_SCORE, MORNING_SELL_PCT,
                    MX_CAP, OUT_DIR, TOP10_DIR, MxError)

REPO_LIB = os.path.join(os.path.expanduser("~"),
                        "workspace/uzi-skill/skills/deep-analysis/scripts")
sys.path.insert(0, REPO_LIB)


class _Tee:
    """Duplicate stdout to the run log (留痕); console output unchanged."""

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


def install_run_log(datestr, today, mode):
    """Append this run's stdout to OUT_DIR/logs/morning_mx_<datestr>.log.
    Logging must never break trading: any failure leaves stdout alone."""
    try:
        log_dir = os.path.join(OUT_DIR, "logs")
        os.makedirs(log_dir, exist_ok=True)
        f = open(os.path.join(log_dir, "morning_mx_%s.log" % datestr),
                 "a", encoding="utf-8")
        f.write("\n=== mx_buy_open run %s CST date=%s mode=%s ===\n"
                % (datetime.now(mx_api.CST).strftime("%Y-%m-%d %H:%M:%S"),
                   today, mode))
        f.flush()
        sys.stdout = _Tee(sys.stdout, f)
    except Exception:  # noqa: BLE001
        pass


def skip_entry(r, reason, quote=None, shares=None, cost=None, pos=None,
               spent=None):
    """Morning-JSON trace record for one skipped MX candidate (留痕).
    Additive fields only; reason text mirrors the printed SKIP line."""
    entry = {"symbol": "%s.%s" % (r["code"], r["market"]), "name": r.get("name"),
             "reason": reason, "score": r.get("score"),
             "coverage": r.get("coverage"), "is_st": r.get("is_st", False),
             "quote": quote, "sized_shares": shares,
             "est_cost": round(cost, 2) if cost is not None else None}
    if pos is not None:
        entry["tier"] = pos.get("label")
        if pos.get("single_pct") is not None:
            entry["tier_cap_cny"] = round(MX_CAP * pos["single_pct"] / 100.0, 2)
    if spent is not None:
        entry["spent_yuan"] = round(spent, 2)
    return entry


def seed_stop_list(today, phase):
    print("--- seeding MX stop list (%s) ---" % phase)
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watch_stops_mx.py")
    try:
        out = subprocess.run(
            ["python3", script, "--check-only", today],
            capture_output=True, text=True, timeout=120)
        print(out.stdout.strip() or "(no output)")
        if out.stderr.strip():
            print("STDERR:", out.stderr.strip()[:500])
    except Exception as e:  # noqa: BLE001
        print("MX-STOP-SEED-WARN (%s): %s" % (phase, e))


def place_trade(side, code6, price, qty, live, label):
    """Market order via /trade. Returns (placed, order_id, status, note)."""
    if not live:
        print("  DRY-RUN WOULD PLACE %s" % label)
        return False, None, None, "dry-run"
    try:
        ok, order_id, status, resp = mx_api.mx_trade(side, code6, price, qty, market=True)
    except Exception as e:  # noqa: BLE001
        print("  FAILED %s: trade call failed: %s" % (label, e))
        return False, None, None, "trade call failed: %s" % e
    if not ok:
        print("  FAILED %s: %s" % (label, json.dumps(resp, ensure_ascii=False)[:300]))
        return False, order_id, status, resp.get("message", resp.get("code", "unknown"))
    print("  PLACED %s: order_id=%s status=%s" % (label, order_id, status))
    return True, order_id, status, "submitted"


def main():
    args = sys.argv[1:]
    live = "--live" in args
    args = [a for a in args if a != "--live" and a != "--dry-run"]
    today = args[0] if args else date.today().isoformat()
    d = date.fromisoformat(today)
    datestr = d.strftime("%Y%m%d")
    mode = "LIVE" if live else "DRY-RUN"
    install_run_log(datestr, today, mode)
    print("=== MX MORNING BUY/SELL %s [%s] ===" % (today, mode))

    days = mx_api.load_calendar()
    if not mx_api.is_trading_day(today, days):
        print("NON_TRADING_DAY %s" % today)
        return 0
    prev_day = mx_api.prev_trading_day(today, days)
    print("prev trading day: %s" % prev_day)

    try:
        bal = mx_api.mx_balance()
        pos_doc = mx_api.mx_positions()
        orders = mx_api.mx_orders()
    except MxError as e:
        print("MX_API_FAIL: %s" % e)
        if live:
            # Failures leave a trace too, so a failed morning never
            # looks like a quiet one in the record.
            os.makedirs(OUT_DIR, exist_ok=True)
            doc = {"date": today, "prev_day": prev_day, "mode": "live",
                   "account": "mx", "status": "api_error", "error": str(e),
                   "sells": [], "buys": [], "skipped": []}
            with open(os.path.join(OUT_DIR, "morning_mx_%s.json" % datestr),
                      "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=2)
            with open(os.path.join(OUT_DIR, "morning_mx_%s.md" % datestr),
                      "w", encoding="utf-8") as f:
                f.write("# 妙想早上买卖 %s\n\n- 状态：api_error（%s）\n" % (today, e))
            print("# morning log: %s" % os.path.join(OUT_DIR, "morning_mx_%s.md" % datestr))
        return 1
    print("MX account %s: avail %s yuan, total %s yuan (calcTime %s)"
          % (bal.get("acc_name"), bal.get("avail_yuan"), bal.get("total_yuan"),
             bal.get("calc_time")))
    positions = pos_doc["positions"]
    if positions:
        print("MX-SHAPE position keys: %s" % sorted(positions[0]["_raw"].keys()))
    if orders:
        print("MX-SHAPE order keys: %s" % sorted(orders[0]["_raw"].keys()))

    state = mx_api.load_state()
    mx_api.refresh_state_from_orders(state, orders)

    seed_stop_list(today, "pre-trade")

    sells, sold_codes, skipped = [], set(), []
    pending_codes = {o["code"] for o in orders if o["pending"] and o["code"]}

    # ---- morning sell: holdings bought on the previous trading day ----
    sell_candidates = []
    for p in positions:
        buy_date, fill_price = mx_api.buy_info_for(p["code"], orders, state)
        fill_price = fill_price or p.get("cost_price")
        if buy_date != prev_day:
            continue
        if not p.get("available"):
            print("SKIP-SELL %s %s: available %s (T+1 or unknown)"
                  % (p.get("name"), p["symbol"], p.get("available")))
            skipped.append({"symbol": p["symbol"], "name": p.get("name"),
                            "reason": "available 0/unknown (T+1)"})
            continue
        if p["code"] in pending_codes:
            print("SKIP-SELL %s %s: order already pending" % (p.get("name"), p["symbol"]))
            skipped.append({"symbol": p["symbol"], "name": p.get("name"),
                            "reason": "order already pending"})
            continue
        if not fill_price:
            print("SKIP-SELL %s %s: no fill price" % (p.get("name"), p["symbol"]))
            skipped.append({"symbol": p["symbol"], "name": p.get("name"),
                            "reason": "no fill price"})
            continue
        sell_candidates.append({"symbol": p["symbol"], "code": p["code"],
                                "name": p.get("name"), "fill": fill_price,
                                "qty": p["available"], "buy_date": buy_date})
    if sell_candidates:
        quotes = mx_api.tencent_quotes([c["symbol"] for c in sell_candidates])
        for c in sell_candidates:
            q = quotes.get(c["code"])
            opn = q[1] if q else None
            cur = q[0] if q else None
            if opn is None and cur is not None:
                opn = cur
                print("  OPEN-FALLBACK %s: Tencent open missing, using current %s"
                      % (c["name"], cur))
            if opn is None:
                print("SKIP-SELL %s %s: no open price" % (c["name"], c["symbol"]))
                skipped.append({"symbol": c["symbol"], "name": c["name"],
                                "reason": "no open price"})
                continue
            threshold = round(c["fill"] * MORNING_SELL_PCT, 2)
            print("SELL-CHECK %s %s: fill %s open %s threshold %s (x1.03) qty %s"
                  % (c["name"], c["symbol"], c["fill"], opn, threshold, c["qty"]))
            if opn < threshold:
                print("  HOLD %s: open %s < %s, keep for swing" % (c["name"], opn, threshold))
                skipped.append({"symbol": c["symbol"], "name": c["name"],
                                "reason": "open %s < %s" % (opn, threshold),
                                "fill": c["fill"], "open": opn,
                                "threshold": threshold})
                continue
            placed, order_id, status, note = place_trade(
                "sell", c["code"], opn, c["qty"], live,
                "SELL %s %s %s shares @ open %s" % (c["name"], c["symbol"], c["qty"], opn))
            sells.append({"symbol": c["symbol"], "name": c["name"], "fill": c["fill"],
                          "open": opn, "threshold": threshold, "qty": c["qty"],
                          "placed": placed, "order_id": order_id,
                          "fill_price": None, "fill_qty": None, "status": note})
            if placed or not live:
                sold_codes.add(c["symbol"])
            if placed:
                state["sells"].append({"code": c["code"], "name": c["name"],
                                        "date": today, "qty": c["qty"],
                                        "est_price": opn, "order_id": order_id,
                                        "fill_price": None, "status": status,
                                        "reason": "morning_sell"})
    else:
        print("No MX holdings bought on the previous trading day; no morning sells.")

    # ---- re-read account (sells may have freed slots/spend) ----
    try:
        bal = mx_api.mx_balance()
        pos_doc = mx_api.mx_positions()
        orders = mx_api.mx_orders()
    except MxError as e:
        print("MX_API_FAIL (re-read): %s" % e)
        return 1
    positions = pos_doc["positions"]
    pending_codes = {o["code"] for o in orders if o["pending"] and o["code"]}
    held_codes = {p["code"] for p in positions}
    spent, spent_basis = mx_api.spent_yuan(positions)
    free_slots = MAX_HOLDINGS - len(positions)
    print("MX account: avail %s yuan, holdings %d/3, free slots %d, "
          "spent %.2f / %.0f yuan cap (%s)"
          % (bal.get("avail_yuan"), len(positions), free_slots, spent, MX_CAP, spent_basis))

    # ---- new buys ----
    buys = []
    ev_files = sorted(glob.glob(os.path.join(TOP10_DIR, "evening_*.json")))
    ev_path = ev_files[-1] if ev_files else None
    ev_date = None
    if ev_path:
        try:
            raw = os.path.basename(ev_path)[8:16]
            ev_date = "%s-%s-%s" % (raw[:4], raw[4:6], raw[6:])
        except Exception:
            ev_date = None
    if not ev_path or ev_date != prev_day:
        print("STALE_EVENING latest=%s date=%s prev_day=%s -- abort buys"
              % (ev_path, ev_date, prev_day))
        skipped.append({"symbol": "—", "name": None,
                        "reason": "buys aborted: stale evening list "
                                  "(latest=%s date=%s prev_day=%s)"
                                  % (ev_path, ev_date, prev_day)})
    elif free_slots <= 0:
        print("SKIP-BUYS: MX holdings full (3/3)")
        # trace only: record which qualifiers the full book turned away
        for r in (mx_api.load_json(ev_path, {}) or {}).get("results", []):
            if r.get("score") is None or r["score"] <= MIN_SCORE:
                continue
            cov = r.get("coverage")
            if cov is None or cov < MIN_COVERAGE:
                skipped.append(skip_entry(r, "coverage %s%% < %s%%" % (cov, MIN_COVERAGE)))
            elif mx_api.EXCLUDE_ST and r.get("is_st"):
                skipped.append(skip_entry(r, "ST excluded"))
            else:
                skipped.append(skip_entry(r, "holdings full (3/3)"))
    else:
        ev = mx_api.load_json(ev_path, {}) or {}
        results = ev.get("results", [])
        candidates = [r for r in results
                      if r.get("score") is not None and r["score"] > MIN_SCORE]
        gated = []
        for r in candidates:
            cov = r.get("coverage")
            if cov is None or cov < MIN_COVERAGE:
                print("SKIP %s %s: coverage %s%% < %s%% (insufficient panel data)"
                      % (r["name"], r["code"], cov, MIN_COVERAGE))
                skipped.append(skip_entry(r, "coverage %s%% < %s%%" % (cov, MIN_COVERAGE)))
                continue
            if mx_api.EXCLUDE_ST and r.get("is_st"):
                print("SKIP %s %s: ST stock excluded from buys" % (r["name"], r["code"]))
                skipped.append(skip_entry(r, "ST excluded"))
                continue
            gated.append(r)
        candidates = gated
        candidates.sort(key=lambda r: -r["score"])
        print("evening %s: %d scored, %d > 65 after gates: %s"
              % (ev_date, len(results), len(candidates), [c["code"] for c in candidates]))
        from lib.a_share_swing import position_for_score

        slots_used = 0
        buy_syms = ["%s.%s" % (r["code"], r["market"]) for r in candidates]
        quotes = mx_api.tencent_quotes(buy_syms) if buy_syms else {}
        for r in candidates:
            ticker = "%s.%s" % (r["code"], r["market"])
            q0 = quotes.get(r["code"])
            quote0 = q0[0] if q0 else None
            if free_slots - slots_used <= 0:
                print("SKIP %s %s: MX holdings full (3/3)" % (r["name"], r["code"]))
                skipped.append(skip_entry(r, "holdings full (3/3)", quote=quote0))
                continue
            if ticker in sold_codes:
                print("SKIP %s %s: sold this morning, no re-buy at the same open"
                      % (r["name"], r["code"]))
                skipped.append(skip_entry(r, "sold this morning", quote=quote0))
                continue
            if r["code"] in held_codes:
                print("SKIP %s %s: already held" % (r["name"], r["code"]))
                skipped.append(skip_entry(r, "already held", quote=quote0))
                continue
            if r["code"] in pending_codes:
                print("SKIP %s %s: order already pending" % (r["name"], r["code"]))
                skipped.append(skip_entry(r, "order already pending", quote=quote0))
                continue
            quote = quote0
            if quote is None or quote <= 0:
                print("SKIP %s %s: no quote" % (r["name"], r["code"]))
                skipped.append(skip_entry(r, "no quote", quote=quote))
                continue
            try:
                pos = position_for_score(r["score"], equity=MX_CAP, price=quote)
                shares = int(pos.get("shares", 0))
            except Exception as e:  # noqa: BLE001
                print("SKIP %s %s: sizing failed (%s)" % (r["name"], r["code"], e))
                skipped.append(skip_entry(r, "sizing failed: %s" % str(e)[:120],
                                          quote=quote))
                continue
            if shares < 100:
                print("SKIP %s %s: sized %d shares < 1 lot (unaffordable on 20000 base)"
                      % (r["name"], r["code"], shares))
                skipped.append(skip_entry(r, "sized %d shares < 1 lot" % shares,
                                          quote=quote, shares=shares,
                                          cost=shares * quote, pos=pos))
                continue
            cost = shares * quote
            fees = mx_api.fees_est(cost)
            if spent + cost + fees > MX_CAP:
                print("SKIP %s %s: cost %.2f+fees %.2f exceeds 20000 cap remainder "
                      "(spent %.2f)" % (r["name"], r["code"], cost, fees, spent))
                skipped.append(skip_entry(r, "exceeds 20000 cap (spent %.2f)" % spent,
                                          quote=quote, shares=shares, cost=cost,
                                          pos=pos, spent=spent))
                continue
            avail = bal.get("avail_yuan")
            if avail is not None and cost + fees > avail:
                print("SKIP %s %s: cost %.2f+fees %.2f exceeds avail balance %s"
                      % (r["name"], r["code"], cost, fees, avail))
                skipped.append(skip_entry(r, "exceeds avail balance",
                                          quote=quote, shares=shares, cost=cost,
                                          pos=pos, spent=spent))
                continue
            placed, order_id, status, note = place_trade(
                "buy", r["code"], quote, shares, live,
                "BUY %s %s %d shares @ ~%s (score %s, %s, est cost %.2f)"
                % (r["name"], ticker, shares, quote, r["score"],
                   pos.get("label"), cost))
            counted = placed or not live
            buys.append({"symbol": ticker, "name": r["name"], "code": r["code"],
                         "score": r["score"], "coverage": r.get("coverage"),
                         "is_st": r.get("is_st", False), "tier": pos.get("label"),
                         "shares": shares,
                         "est_price": quote, "est_cost": round(cost, 2),
                         "placed": placed, "order_id": order_id,
                         "fill_price": None, "fill_qty": None, "status": note})
            if counted:
                spent += cost + fees
                slots_used += 1
            if placed:
                state["buys"].append({"code": r["code"], "name": r["name"],
                                       "date": today, "qty": shares,
                                       "est_price": quote, "order_id": order_id,
                                       "fill_price": None, "status": status})

    # ---- post-buy: wait for fills, then seed the stop list ----
    if live and buys:
        want = {b["code"] for b in buys if b.get("placed")}
        for _ in range(12):
            if not want:
                break
            try:
                held_now = {p["code"] for p in mx_api.mx_positions()["positions"]}
            except MxError:
                break
            want -= held_now
            if not want:
                break
            time.sleep(5)
        if want:
            print("MX-STOP-SEED-WARN: buys not yet in positions after wait: %s"
                  % sorted(want))
    if live and (buys or sells):
        try:
            orders_now = mx_api.mx_orders()
            mx_api.refresh_state_from_orders(state, orders_now)
            # trace enrichment: fill price/qty on the morning-log entries
            by_id = {str(o["order_id"]): o for o in orders_now
                     if o.get("order_id") is not None}
            for entry in buys + sells:
                o = by_id.get(str(entry.get("order_id")))
                if o:
                    if o.get("fill_price") is not None:
                        entry["fill_price"] = o["fill_price"]
                    if o.get("filled_qty") is not None:
                        entry["fill_qty"] = o["filled_qty"]
                    if o.get("status") is not None:
                        entry["order_status"] = o["status"]
        except MxError as e:
            print("MX-WARN: order refresh failed: %s" % e)
    seed_stop_list(today, "post-buy")

    if live:
        mx_api.save_state(state)
        os.makedirs(OUT_DIR, exist_ok=True)
        doc = {"date": today, "prev_day": prev_day, "mode": "live", "account": "mx",
               "balance": {"avail_yuan": bal.get("avail_yuan"),
                           "total_yuan": bal.get("total_yuan")},
               "spent_yuan": round(spent, 2), "cap_yuan": MX_CAP,
               "sells": sells, "buys": buys, "skipped": skipped}
        with open(os.path.join(OUT_DIR, "morning_mx_%s.json" % datestr),
                  "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        lines = ["# 妙想早上买卖 %s" % today, ""]
        lines.append("- 已用额度 %.2f / %.0f 元（持仓成本口径）" % (spent, MX_CAP))
        for s in sells:
            lines.append("- 卖出 %s %s：%s 股，成本 %s，开盘 %s（阈值 %s），%s，订单 %s" % (
                s["name"], s["symbol"], s["qty"], s["fill"], s["open"],
                s["threshold"], s["status"], s["order_id"]))
        for b in buys:
            lines.append("- 买入 %s %s：%s 股 @ ~%s，分数 %s，预估 %.2f 元，%s，订单 %s" % (
                b["name"], b["symbol"], b["shares"], b["est_price"], b["score"],
                b["est_cost"], b["status"], b["order_id"]))
        for s in skipped:
            lines.append("- 跳过 %s：%s" % (s["symbol"], s["reason"]))
        if not sells and not buys and not skipped:
            lines.append("- 今天早上无买卖操作")
        with open(os.path.join(OUT_DIR, "morning_mx_%s.md" % datestr),
                  "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print("# morning log: %s" % os.path.join(OUT_DIR, "morning_mx_%s.md" % datestr))
    print("DONE sells=%d buys=%d skipped=%d mode=%s" % (len(sells), len(buys), len(skipped), mode))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
