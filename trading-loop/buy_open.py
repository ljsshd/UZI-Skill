#!/usr/bin/env python3
"""RETIRED 2026-12-07 -- replaced by afternoon_hybrid.py (hybrid loop:
14:30 screen -> UZI -> same-afternoon buys -> next-day exits). Morning
runs no longer execute; kept for reference/history only. Do not wire
to cron.

Morning buy/sell for the new daily loop (09:31, Mon-Fri).

Usage:
  python3 ~/workspace/uzi-swing-top10/buy_open.py [--date YYYY-MM-DD] [--live] [--dry-run]

  Default is DRY-RUN: prints what it would do, places NO orders.
  --live places real orders. --dry-run is explicit dry-run.

Order of operations:
  (a) Trading-day check via GameTrader /me session.date (not today ->
      silent exit 0).
  (b) MORNING SELL (Douyin rule): for each holding bought on the PREVIOUS
      trading day, get today's open price (Tencent qt.gtimg.cn field 5,
      fallback GameTrader ticker price); if open >= fill x 1.03, market-sell
      all available shares (preview first, requestId
      morn-<6-digit code>-<YYYYMMDD>-<8 hex>). T+1 is satisfied by
      construction (bought yesterday, sold today).
  (c) NEW BUYS: read the latest evening_*.json; it must be from the
      previous trading day or buys are aborted (never trade on a stale
      list). For stocks scoring strictly > 65, market-buy at open, ALL of
      them, up to max 3 holdings total; sized by
      lib.a_share_swing.position_for_score (single-stock tiers; 65-79 ->
      30% of equity, >=80 -> 40%); candidates in score order; skip if the
      sized cost exceeds remaining cash, if already held, if a pending
      order exists, or if the stock was just sold in this morning's sell
      phase (never sell and re-buy the same shares at the same open).
      Preview before each order (preview failure = warn and proceed;
      /order is the authority). requestId
      buy-<6-digit code>-<YYYYMMDD>-<8 hex>.
  (d) Seed the stop list: run watch_stops.py --check-only afterwards so
      new holdings are watched the same day.
  Live mode writes a morning log (morning_YYYYMMDD.md + .json) to the
  GameTrader goal's hidden_files for the close review to read. Dry-run
  writes nothing (stdout only) and places no orders.

Safety: orders are placed ONLY with --live. Never sells except the
morning-sell rule above (stop-loss sells are watch_stops.py's job).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from datetime import date, datetime, timezone, timedelta

HOME = os.path.expanduser("~")
GT = os.path.join(HOME, "workspace/custom-connectors/custom.gametrader/bin/gametrader.py")
TOP10_DIR = os.path.join(HOME, "workspace/uzi-swing-top10")
CACHE_DIR = os.path.join(HOME, "workspace/uzi-skill/skills/deep-analysis/scripts/.cache")
REPO_LIB = os.path.join(HOME, "workspace/uzi-skill/skills/deep-analysis/scripts")
OUT_DIR = os.path.join(HOME, "workspace/goals/gametrader-simulated-a-share-trading/hidden_files")
sys.path.insert(0, REPO_LIB)
CST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
MIN_SCORE = 65
MAX_HOLDINGS = 3
MORNING_SELL_PCT = 1.03
# Tradability gates (2026-12-06 proposal, pending user approval):
# - coverage: evening results carry UZI integrity coverage_pct; Dec 3-4
#   "review passed" pools sat at 89-94%, while 龙芯中科 at 78% was flagged
#   as not tradable. 85% keeps the 89% floor with a small margin.
# - ST: screen records is_st but never filters; ST names carry delisting
#   risk and 5% limits, so exclude them from buys unless user says keep.
MIN_COVERAGE = 85.0
EXCLUDE_ST = True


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
    """Append this run's stdout to OUT_DIR/logs/morning_<datestr>.log.
    Logging must never break trading: any failure leaves stdout alone."""
    try:
        log_dir = os.path.join(OUT_DIR, "logs")
        os.makedirs(log_dir, exist_ok=True)
        f = open(os.path.join(log_dir, f"morning_{datestr}.log"), "a", encoding="utf-8")
        f.write(f"\n=== buy_open run {datetime.now(CST).strftime('%Y-%m-%d %H:%M:%S')} "
                f"CST date={today} mode={mode} ===\n")
        f.flush()
        sys.stdout = _Tee(sys.stdout, f)
    except Exception:  # noqa: BLE001
        pass


def skip_entry(r, reason, quote=None, shares=None, cost=None, pos=None,
               equity=None, cash_left=None):
    """Morning-JSON trace record for one skipped candidate (留痕).
    Additive fields only; reason text mirrors the printed SKIP line."""
    entry = {"symbol": f"{r['code']}.{r['market']}", "name": r.get("name"),
             "reason": reason, "score": r.get("score"),
             "coverage": r.get("coverage"), "is_st": r.get("is_st", False),
             "quote": quote, "sized_shares": shares,
             "est_cost": round(cost, 2) if cost is not None else None}
    if pos is not None:
        entry["tier"] = pos.get("label")
        if equity is not None and pos.get("single_pct") is not None:
            entry["tier_cap_cny"] = round(equity * pos["single_pct"] / 100.0, 2)
    if cash_left is not None:
        entry["cash_left"] = round(cash_left, 2)
    return entry


def order_fill(order):
    """(fill_price, fill_qty) from a GameTrader order dict, (None, None)
    when the response does not carry them yet."""
    if not order:
        return None, None
    fp = order.get("fillPrice")
    fq = None
    for k in ("filledQuantity", "filledQty", "fillQty", "filled", "dealQty"):
        if order.get(k) is not None:
            fq = order.get(k)
            break
    return fp, fq


def gt(*args):
    out = subprocess.run(["python3", GT, *args], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"gametrader {' '.join(args)} failed: {out.stderr[:200]}")
    return json.loads(out.stdout)


def gt_me(retries=4):
    """Fetch /me with retries. Returns the account dict on success.

    The helper returns API error bodies (e.g. 500 SERVER_ERROR) as a
    normal JSON result, so a bare gt("me") can hand back an error dict
    with no session/cash keys. Treating that as data misclassifies an
    API outage as a non-trading day / empty account. Validate the
    shape, retry with backoff, and raise on persistent failure so the
    caller fails loudly instead of trading (or skipping) blind."""
    last = None
    for i in range(retries):
        try:
            me = gt("me")
        except Exception as e:  # noqa: BLE001
            last = e
            me = None
        if isinstance(me, dict) and "session" in me and "cash" in me:
            return me
        if isinstance(me, dict) and me.get("code"):
            last = RuntimeError(f"API error {me.get('code')}: {me.get('message')}")
        else:
            last = RuntimeError(f"unexpected /me response: {str(me)[:120]}")
        if i < retries - 1:
            time.sleep(15 * (i + 1))
    raise RuntimeError(f"GameTrader /me unavailable after {retries} attempts: {last}")


def write_morning_trace(datestr, today, prev_day, sells, buys, skipped,
                        status="ok", error=None):
    """Write the durable morning trace (morning_YYYYMMDD.json/.md).

    Live runs only (the caller gates on `live`). Failures write a
    trace too (status=api_error) so a failed morning never looks like
    a quiet one in the record."""
    os.makedirs(OUT_DIR, exist_ok=True)
    doc = {"date": today, "prev_day": prev_day, "mode": "live",
           "status": status, "sells": sells, "buys": buys, "skipped": skipped}
    if error:
        doc["error"] = error
    with open(os.path.join(OUT_DIR, f"morning_{datestr}.json"), "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    lines = [f"# 早上买卖 {today}", ""]
    if status != "ok":
        lines.append(f"- 状态：{status}（{error}）")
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
    with open(os.path.join(OUT_DIR, f"morning_{datestr}.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"# morning log: {os.path.join(OUT_DIR, f'morning_{datestr}.md')}")


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def prev_trading_day(today, days):
    if today in days:
        i = days.index(today)
        if i >= 1:
            return days[i - 1]
    return (date.fromisoformat(today) - timedelta(days=1)).isoformat()


def tencent_quotes(symbols):
    """Batch Tencent quotes. Returns {code6: (current, open, prev_close)}.
    Field 3 = current price, field 5 = today's open, field 4 = prev close."""
    import requests

    out = {}
    prefixed = []
    for s in symbols:
        code = s.split(".")[0]
        mkt = s.split(".")[1] if "." in s else "SZ"
        prefixed.append(("sh" if mkt == "SH" else "bj" if mkt == "BJ" else "sz") + code)
    try:
        r = requests.get("https://qt.gtimg.cn/q=" + ",".join(prefixed),
                         timeout=45, headers=UA)
        for chunk in r.text.strip().split(";"):
            chunk = chunk.strip()
            if not chunk or "=" not in chunk:
                continue
            f = chunk.split("=", 1)[1].strip().strip('"').split("~")
            if len(f) < 6:
                continue
            try:
                code = f[2]
                cur = float(f[3])
                prev = float(f[4])
                opn = float(f[5]) if f[5] else None
                if cur > 0:
                    out[code] = (cur, opn, prev)
            except ValueError:
                continue
    except Exception as e:  # noqa: BLE001
        print(f"TENCENT-WARN quote fetch failed: {e}")
    return out


def place_order(body, live, dry_label):
    """Preview first (warn-and-proceed on failure), then place if live.
    Returns (placed_bool, order_dict_or_None, note)."""
    try:
        prev = gt("preview", json.dumps(body, ensure_ascii=False))
        print(f"  PREVIEW {dry_label}: {json.dumps(prev, ensure_ascii=False)[:200]}")
    except Exception as e:  # noqa: BLE001
        print(f"  PREVIEW-WARN {dry_label}: preview failed ({e}) -- proceeding anyway")
    if not live:
        print(f"  DRY-RUN WOULD PLACE {dry_label}")
        return False, None, "dry-run"
    try:
        res = gt("order", json.dumps(body, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        print(f"  FAILED {dry_label}: order call failed: {e}")
        return False, None, f"order call failed: {e}"
    order = res.get("order", {})
    if res.get("code") or not order:
        print(f"  FAILED {dry_label}: {json.dumps(res, ensure_ascii=False)[:200]}")
        return False, None, res.get("message", res.get("code", "unknown"))
    print(f"  PLACED {dry_label}: order_id={order.get('id')} status={order.get('status')}")
    return True, order, order.get("status", "submitted")


def main():
    args = sys.argv[1:]
    live = "--live" in args
    args = [a for a in args if a != "--live" and a != "--dry-run"]
    today = args[0] if args else date.today().isoformat()
    d = date.fromisoformat(today)
    datestr = d.strftime("%Y%m%d")
    mode = "LIVE" if live else "DRY-RUN"
    install_run_log(datestr, today, mode)
    print(f"=== MORNING BUY/SELL {today} [{mode}] ===")

    cal = load_json(os.path.join(TOP10_DIR, "backtest_cache/calendar.json"), {})
    days = cal.get("days", []) if cal else []
    prev_day = prev_trading_day(today, days)
    try:
        me = gt_me()
    except RuntimeError as e:
        # An API outage is NOT a non-trading day: fail loudly with a
        # trace so the morning is never silently skipped.
        print(f"API_ERROR {today}: {e} (calendar says trading day: "
              f"{today in days}) -- aborting, no orders placed")
        if live:
            write_morning_trace(datestr, today, prev_day, [], [], [],
                                status="api_error", error=str(e))
        return 1
    session = me.get("session", {})
    if session.get("date") != today:
        print(f"NON_TRADING_DAY {today} (last session {session.get('date')})")
        return 0
    print(f"prev trading day: {prev_day}")

    holdings = me.get("holdings", [])
    orders = me.get("orders", [])
    pending_syms = {o["symbol"] for o in orders if o.get("status") == "pending"}
    fills = {}
    for o in orders:
        if o.get("side") == "buy" and o.get("status") == "filled":
            sym = o.get("symbol")
            prev_fill = fills.get(sym)
            if prev_fill is None or (o.get("createdAt") or 0) > (prev_fill.get("createdAt") or 0):
                fills[sym] = o

    # Seed the stop list up front: refreshes stop_list.json with current
    # holdings so the 09:30 hook poll is never working from yesterday's
    # list. Seeded again after buys (section d) for new positions.
    print("--- seeding stop list (pre-trade) ---")
    try:
        out = subprocess.run(["python3", os.path.join(TOP10_DIR, "watch_stops.py"),
                              "--check-only", today],
                             capture_output=True, text=True, timeout=120)
        print(out.stdout.strip() or "(no output)")
    except Exception as e:  # noqa: BLE001
        print(f"STOP-SEED-WARN (pre-trade): {e}")

    sells, sold_codes, skipped, buys = [], set(), [], []
    # ---- (b) morning sell ----
    sell_candidates = []
    for h in holdings:
        sym = h["symbol"]
        fill = fills.get(sym, {})
        fill_price = fill.get("fillPrice") or h.get("averageCost")
        buy_date = None
        if fill.get("createdAt"):
            buy_date = datetime.fromtimestamp(fill["createdAt"] / 1000, tz=CST).date().isoformat()
        if buy_date != prev_day:
            continue
        if h.get("available", 0) <= 0:
            print(f"SKIP-SELL {h.get('name')} {sym}: available 0 (T+1)")
            skipped.append({"symbol": sym, "name": h.get("name"),
                            "reason": "sell skipped: available 0 (T+1)"})
            continue
        if sym in pending_syms:
            print(f"SKIP-SELL {h.get('name')} {sym}: order already pending")
            skipped.append({"symbol": sym, "name": h.get("name"),
                            "reason": "sell skipped: order already pending"})
            continue
        sell_candidates.append({"symbol": sym, "name": h.get("name"),
                                "fill": fill_price, "qty": h.get("available", 0),
                                "buy_date": buy_date})
    if sell_candidates:
        quotes = tencent_quotes([c["symbol"] for c in sell_candidates])
        for c in sell_candidates:
            code6 = c["symbol"].split(".")[0]
            q = quotes.get(code6)
            opn = q[1] if q else None
            cur = q[0] if q else None
            if opn is None:
                # fallback: GameTrader current price (~open at 09:31)
                try:
                    time.sleep(1.2)
                    tk = gt("ticker", c["symbol"])["items"][0]
                    cur = tk.get("price")
                    opn = cur
                    print(f"  OPEN-FALLBACK {c['name']}: Tencent open missing, using GT price {cur}")
                except Exception as e:  # noqa: BLE001
                    print(f"SKIP-SELL {c['name']} {c['symbol']}: no open price ({e})")
                    skipped.append({"symbol": c["symbol"], "name": c["name"],
                                    "reason": "no open price"})
                    continue
            threshold = round(c["fill"] * MORNING_SELL_PCT, 2)
            print(f"SELL-CHECK {c['name']} {c['symbol']}: fill {c['fill']} open {opn} "
                  f"threshold {threshold} (x1.03) qty {c['qty']}")
            if opn is None or opn < threshold:
                print(f"  HOLD {c['name']}: open {opn} < {threshold}, keep for swing")
                skipped.append({"symbol": c["symbol"], "name": c["name"],
                                "reason": f"open {opn} < {threshold}",
                                "fill": c["fill"], "open": opn,
                                "threshold": threshold})
                continue
            body = {"symbol": c["symbol"], "side": "sell", "type": "market",
                    "quantity": c["qty"],
                    "requestId": f"morn-{code6}-{datestr}-{uuid.uuid4().hex[:8]}"}
            placed, order, note = place_order(
                body, live, f"SELL {c['name']} {c['symbol']} {c['qty']} shares @ open {opn}")
            s_fill_price, s_fill_qty = order_fill(order)
            sells.append({"symbol": c["symbol"], "name": c["name"], "fill": c["fill"],
                          "open": opn, "threshold": threshold, "qty": c["qty"],
                          "placed": placed, "order_id": (order or {}).get("id"),
                          "fill_price": s_fill_price, "fill_qty": s_fill_qty,
                          "status": note})
            if placed or not live:
                # live: actually sold. dry-run: would have sold -- either way
                # the stock must not be re-bought at the same open below.
                sold_codes.add(c["symbol"])
    else:
        print("No holdings bought on the previous trading day; no morning sells.")

    # ---- re-read account (sells may have freed cash/slots) ----
    try:
        me = gt_me()
    except RuntimeError as e:
        print(f"API_ERROR {today}: account re-read failed: {e} -- "
              "aborting buys (sells already placed are in the trace)")
        if live:
            write_morning_trace(datestr, today, prev_day, sells, buys, skipped,
                                status="api_error_mid_run", error=str(e))
        return 1
    holdings = me.get("holdings", [])
    orders = me.get("orders", [])
    pending_syms = {o["symbol"] for o in orders if o.get("status") == "pending"}
    held_syms = {h["symbol"] for h in holdings}
    cash = me.get("cash")
    equity = me.get("equity") or cash
    free_slots = MAX_HOLDINGS - len(holdings)
    print(f"account: cash {cash}, equity {equity}, holdings {len(holdings)}/3, "
          f"free slots {free_slots}")

    # ---- (c) new buys ----
    import glob
    ev_files = sorted(glob.glob(os.path.join(TOP10_DIR, "evening_*.json")))
    ev_path = ev_files[-1] if ev_files else None
    ev_date = None
    if ev_path:
        try:
            ev_date = os.path.basename(ev_path)[8:16]
            ev_date = f"{ev_date[:4]}-{ev_date[4:6]}-{ev_date[6:]}"
        except Exception:
            ev_date = None
    if not ev_path or ev_date != prev_day:
        print(f"STALE_EVENING latest={ev_path} date={ev_date} prev_day={prev_day} "
              "-- abort buys, do not trade on a stale list")
        skipped.append({"symbol": "—", "name": None,
                        "reason": f"buys aborted: stale evening list "
                                  f"(latest={ev_path} date={ev_date} prev_day={prev_day})"})
    elif free_slots <= 0:
        print("SKIP-BUYS: holdings full (3/3)")
        # trace only: record which qualifiers the full book turned away
        for r in (load_json(ev_path, {}) or {}).get("results", []):
            if r.get("score") is None or r["score"] <= MIN_SCORE:
                continue
            cov = r.get("coverage")
            if cov is None or cov < MIN_COVERAGE:
                skipped.append(skip_entry(r, f"coverage {cov}% < {MIN_COVERAGE}%"))
            elif EXCLUDE_ST and r.get("is_st"):
                skipped.append(skip_entry(r, "ST excluded"))
            else:
                skipped.append(skip_entry(r, "holdings full (3/3)"))
    else:
        ev = load_json(ev_path, {})
        results = ev.get("results", [])
        candidates = [r for r in results
                      if r.get("score") is not None and r["score"] > MIN_SCORE]
        gated = []
        for r in candidates:
            cov = r.get("coverage")
            if cov is None or cov < MIN_COVERAGE:
                print(f"SKIP {r['name']} {r['code']}: coverage {cov}% < {MIN_COVERAGE}% "
                      "(insufficient panel data, not tradable)")
                skipped.append(skip_entry(r, f"coverage {cov}% < {MIN_COVERAGE}%"))
                continue
            if EXCLUDE_ST and r.get("is_st"):
                print(f"SKIP {r['name']} {r['code']}: ST stock excluded from buys")
                skipped.append(skip_entry(r, "ST excluded"))
                continue
            gated.append(r)
        candidates = gated
        candidates.sort(key=lambda r: -r["score"])
        print(f"evening {ev_date}: {len(results)} scored, {len(candidates)} > 65: "
              f"{[c['code'] for c in candidates]}")
        from lib.a_share_swing import position_for_score

        cash_left = cash
        slots_used = 0  # buys placed (live) or would-placed (dry-run); failed orders don't consume a slot
        buy_syms = [f"{r['code']}.{r['market']}" for r in candidates]
        quotes = tencent_quotes(buy_syms) if buy_syms else {}
        for r in candidates:
            ticker = f"{r['code']}.{r['market']}"
            q0 = quotes.get(r["code"])
            quote0 = q0[0] if q0 else None
            if free_slots - slots_used <= 0:
                print(f"SKIP {r['name']} {r['code']}: holdings full (3/3)")
                skipped.append(skip_entry(r, "holdings full (3/3)", quote=quote0))
                continue
            if ticker in held_syms:
                print(f"SKIP {r['name']} {r['code']}: already held")
                skipped.append(skip_entry(r, "already held", quote=quote0))
                continue
            if ticker in pending_syms:
                print(f"SKIP {r['name']} {r['code']}: order already pending")
                skipped.append(skip_entry(r, "order already pending", quote=quote0))
                continue
            if ticker in sold_codes:
                print(f"SKIP {r['name']} {r['code']}: sold this morning, no re-buy at the same open")
                skipped.append(skip_entry(r, "sold this morning", quote=quote0))
                continue
            code6 = r["code"]
            quote = quote0
            if quote is None:
                try:
                    time.sleep(1.2)
                    quote = gt("ticker", ticker)["items"][0].get("price")
                except Exception as e:  # noqa: BLE001
                    print(f"SKIP {r['name']} {r['code']}: quote failed ({e})")
                    skipped.append(skip_entry(r, f"quote failed: {str(e)[:120]}"))
                    continue
            if quote is None or quote <= 0:
                print(f"SKIP {r['name']} {r['code']}: no quote")
                skipped.append(skip_entry(r, "no quote", quote=quote))
                continue
            try:
                pos = position_for_score(r["score"], equity=equity, price=quote)
                shares = int(pos.get("shares", 0))
            except Exception as e:  # noqa: BLE001
                print(f"SKIP {r['name']} {r['code']}: sizing failed ({e})")
                skipped.append(skip_entry(r, f"sizing failed: {str(e)[:120]}",
                                          quote=quote))
                continue
            if shares < 100:
                print(f"SKIP {r['name']} {r['code']}: sized {shares} shares < 1 lot")
                skipped.append(skip_entry(r, f"sized {shares} shares < 1 lot",
                                          quote=quote, shares=shares,
                                          cost=shares * quote, pos=pos,
                                          equity=equity))
                continue
            cost = shares * quote
            fees = max(0.0003 * cost, 5.0)
            if cash_left is None or cost + fees > cash_left:
                print(f"SKIP {r['name']} {r['code']}: cost {cost:.2f}+fees {fees:.2f} "
                      f"exceeds cash left {cash_left}")
                skipped.append(skip_entry(r, "cost+fees exceeds cash left",
                                          quote=quote, shares=shares, cost=cost,
                                          pos=pos, equity=equity,
                                          cash_left=cash_left))
                continue
            body = {"symbol": ticker, "side": "buy", "type": "market",
                    "quantity": shares,
                    "requestId": f"buy-{code6}-{datestr}-{uuid.uuid4().hex[:8]}"}
            placed, order, note = place_order(
                body, live,
                f"BUY {r['name']} {ticker} {shares} shares @ ~{quote} "
                f"(score {r['score']}, {pos.get('label')}, est cost {cost:.2f})")
            counted = placed or not live  # dry-run would-place counts for allocation
            b_fill_price, b_fill_qty = order_fill(order)
            buys.append({"symbol": ticker, "name": r["name"], "code": code6,
                         "score": r["score"], "coverage": r.get("coverage"),
                         "is_st": r.get("is_st", False), "tier": pos.get("label"),
                         "shares": shares,
                         "est_price": quote, "est_cost": round(cost, 2),
                         "placed": placed, "order_id": (order or {}).get("id"),
                         "fill_price": b_fill_price, "fill_qty": b_fill_qty,
                         "status": note})
            if counted:
                cash_left -= (cost + fees)
                slots_used += 1

    # ---- (d) seed the stop list ----
    if live and buys:
        # Market orders may fill a few seconds after placement; wait until
        # placed buys show up in holdings so the seeded stop list includes
        # them (otherwise the hook never watches them today).
        want = {b["symbol"] for b in buys if b.get("placed")}
        for _ in range(12):
            if not want:
                break
            try:
                held_now = {h["symbol"] for h in gt("me").get("holdings", [])}
            except Exception:
                break
            want -= held_now
            if not want:
                break
            time.sleep(5)
        if want:
            print(f"STOP-SEED-WARN: buys not yet in holdings after wait: {sorted(want)}")
        # trace enrichment: fill price/qty from the freshest order records
        try:
            fresh_orders = {str(o.get("id")): o for o in gt("me").get("orders", [])}
            for entry in buys + sells:
                o = fresh_orders.get(str(entry.get("order_id")))
                if o:
                    fp, fq = order_fill(o)
                    if fp is not None:
                        entry["fill_price"] = fp
                    if fq is not None:
                        entry["fill_qty"] = fq
                    if o.get("status"):
                        entry["order_status"] = o.get("status")
        except Exception as e:  # noqa: BLE001
            print(f"FILL-TRACE-WARN: order re-read failed: {e}")
    print("--- seeding stop list (watch_stops.py --check-only) ---")
    try:
        out = subprocess.run(["python3", os.path.join(TOP10_DIR, "watch_stops.py"),
                              "--check-only", today],
                             capture_output=True, text=True, timeout=120)
        print(out.stdout.strip() or "(no output)")
        if out.stderr.strip():
            print("STDERR:", out.stderr.strip()[:500])
    except Exception as e:  # noqa: BLE001
        print(f"STOP-SEED-WARN: {e}")

    # ---- morning log (live only) ----
    if live:
        write_morning_trace(datestr, today, prev_day, sells, buys, skipped)
    print(f"DONE sells={len(sells)} buys={len(buys)} skipped={len(skipped)} mode={mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
