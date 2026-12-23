"""Daily close review for the MX simulated A-share account (MX only
since 2026-12-22; GameTrader leg removed by Taro).

Usage:
  python3 ~/workspace/uzi-swing-top10/review.py [YYYY-MM-DD]

Reads the MX account (via _mx_section), the evening
panel scores (evening_YYYYMMDD.json, fallback UZI cache synthesis.json /
panel.json / raw_data.json), today's screened top 10
(screen_YYYYMMDD.json), the morning buy/sell log (morning_YYYYMMDD.json),
and the MX/push2 source stats. Appends one row per top-10 stock to
score_ledger.csv and writes REVIEW_YYYYMMDD.md, both under the trading
goal's hidden_files. Prints the review text to stdout.

Stop/target are the panel battle_plan ratios from the FILL price:
stop = fill x 0.85, target = fill x 1.25 (changed from -7%/+15%/+25% on
2026-12-04, per the user's decision that stop/TP come from UZI per-stock
analysis, not fixed rules). The +15% half-sell level is dropped.

Note: the evening score is computed AFTER the close using today's data,
so "evening score vs today move" is a contemporaneous comparison, not a
prediction test the way the old morning-score comparison was.

Prints NON_TRADING_DAY and exits 0 when today was not a trading day
(calendar check). Never places, cancels or changes any
order. Never writes to MEMORY.md.

Also records win rates (added 2026-12-06, user decision "option A": skip
unaffordable qualifiers automatically, just record the win rate). Bought
trades are FIFO-matched from orders accumulated in winrate_state.json
(the /me orders list may be windowed). Evening qualifiers (score > 65)
that buy_open.py skipped are shadow-tracked from that morning's open
price under the live exit rules (T+2 morning sell at open >= fill x 1.03;
stop fill x 0.85; target fill x 1.25; same-day stop+target counts the
stop first; 10 trading days -> day-10 close) in skipped_ledger.csv.
Reporting only: the win-rate block never trades and its failure never
breaks the rest of the review.

Reports the MX （妙想） simulated portfolio: balance vs the CNY 20,000
self-set cap, positions with stop/target distance, and MX closed-trade
win rate. MX API failure degrades to a note.

Hybrid mode (2026-12-07): when afternoon_mx_YYYYMMDD.json exists, the
review covers the hybrid loop instead -- today's Day-1 exits (entry/
exit/P&L/reason incl. gap flag, days held 1), this afternoon's new
buys with their UZI stop/target + distance, holdings distances from
the stored hybrid levels, afternoon scores into score_ledger.csv, and
skipped-qualifier shadow tracking under the hybrid exit rules (Day-1
only: low<=stop -> stop, high>=target -> target, else close-exit at
the close; same-day stop+target counts the stop first; exits at exact
level prices, no fees/slippage -- slightly optimistic). Trading-day
check is calendar-first; a GT API outage degrades to a trace-based
review with a loud note instead of misreading as a non-trading day.
Dates without an afternoon trace keep the legacy swing review.
"""
import csv
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime, timezone, timedelta

HOME = os.path.expanduser("~")
TOP10_DIR = os.environ.get("REVIEW_TOP10_DIR", os.path.join(HOME, "workspace/uzi-swing-top10"))
CACHE_DIR = os.environ.get("REVIEW_CACHE_DIR", os.path.join(HOME, "workspace/uzi-skill/skills/deep-analysis/scripts/.cache"))
OUT_DIR = os.environ.get("REVIEW_OUT_DIR", os.path.join(HOME, "workspace/goals/gametrader-simulated-a-share-trading/hidden_files"))
CST = timezone(timedelta(hours=8))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mx_api  # MX dual-account section (2026-12-06); fixture-aware via MX_FIXTURE
import hybrid_common as hc  # hybrid levels/exits stores (2026-12-07)

BUY_RULES = {"stop_pct": -0.15, "tp_pct": 0.25}  # panel battle_plan ratios from fill price

# Test hooks (inert unless the env vars are set; production cron sets none):
# REVIEW_BARS_FIXTURE: JSON file {code: [[date, open, high, low, close], ...]}
#   -- shadow bars come from the fixture instead of akshare.
def _load_fixture(env_name):
    path = os.environ.get(env_name)
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


BARS_FIXTURE = _load_fixture("REVIEW_BARS_FIXTURE")
TICKER_SLEEP = 0




def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def count_signals(panel):
    bulls = bears = 0
    sd = panel.get("signal_distribution") or panel.get("vote_distribution") or {}
    if isinstance(sd, dict):
        for k, v in sd.items():
            kl = str(k).lower()
            if isinstance(v, (int, float)):
                if "bull" in kl:
                    bulls += int(v)
                elif "bear" in kl:
                    bears += int(v)
    if bulls == 0 and bears == 0:
        for key in ("voters", "panel", "investors", "votes"):
            rows = panel.get(key)
            if isinstance(rows, list):
                for r in rows:
                    if isinstance(r, dict):
                        s = str(r.get("signal", "")).lower()
                        if "bull" in s:
                            bulls += 1
                        elif "bear" in s:
                            bears += 1
                break
    return bulls, bears


def _mtime_cst_date(path):
    try:
        return datetime.fromtimestamp(os.path.getmtime(path), tz=CST).date().isoformat()
    except Exception:
        return None


def wait_for_evening(ev_path, screen_path, max_wait=900, poll=30):
    """Wait for today's evening_*.json if today's screen already exists.

    The evening cron (15:05) runs UZI on 10 stocks sequentially (~30 min,
    longer when push2 rate-limit sleeps hit), so the 15:45 review can start
    before evening_YYYYMMDD.json is written. Without this wait the review
    would fall back to UZI cache files that may still hold a previous day's
    scores and would write those stale scores into score_ledger.csv, where
    the (date, code) dedupe would then block the correct values forever.
    Returns True when the evening file is present.
    """
    if os.path.exists(ev_path):
        return True
    if not os.path.exists(screen_path):
        return False
    waited = 0
    while waited < max_wait:
        time.sleep(poll)
        waited += poll
        if os.path.exists(ev_path):
            print("# evening file appeared after %ds wait" % waited, file=sys.stderr)
            return True
    print("# evening file still missing after %ds; proceeding without it" % max_wait,
          file=sys.stderr)
    return False


# ---------------------------------------------------------------------------
# Win-rate recording (2026-12-06). Reporting only; never trades.
#
# State: winrate_state.json in OUT_DIR -- accumulated orders (by id),
# processed buy dates, shadow positions. skipped_ledger.csv is rewritten
# from state each run. Shadow assumptions (also printed in the review):
# hypothetical fill = the skip morning's open; exit checks start the
# first trading day AFTER the buy day (T+1: same-day shares cannot be
# sold); stop/target exits use the exact level price (no gap slippage,
# no fees); same-day stop+target counts the stop first (conservative).
# ---------------------------------------------------------------------------

WINRATE_STATE_PATH = os.path.join(OUT_DIR, "winrate_state.json")
SKIPPED_CSV_PATH = os.path.join(OUT_DIR, "skipped_ledger.csv")
BARS_CACHE_DIR = os.path.join(OUT_DIR, "bars_cache")
CALENDAR_PATH = os.environ.get(
    "REVIEW_CALENDAR", os.path.join(TOP10_DIR, "backtest_cache/calendar.json"))
MIN_SCORE = 65
# Tradability gates, mirroring buy_open.py (approved 2026-12-06): keep in sync.
MIN_COVERAGE = 85.0
EXCLUDE_ST = True
MAX_HOLDINGS = 3
SHADOW_STOP_MULT = 0.85
SHADOW_TARGET_MULT = 1.25
SHADOW_MORNING_MULT = 1.03
SHADOW_TIME_STOP_DAYS = 10
WINRATE_INFO = {}

_BARS_FETCH_SCRIPT = r"""
import json
import sys

import akshare as ak

codes = sys.argv[1].split(",")
start = sys.argv[2].replace("-", "")
end = sys.argv[3].replace("-", "")


def sina_symbol(code):
    if code.startswith(("6", "9")):
        return "sh" + code
    if code.startswith(("4", "8")):
        return "bj" + code
    return "sz" + code


def rows_em(df):
    cols = list(df.columns)

    def pick(row, name, pos):
        return row[name] if name in cols else row.iloc[pos]

    return [[str(pick(r, "日期", 0))[:10],
             float(pick(r, "开盘", 2)),
             float(pick(r, "最高", 4)),
             float(pick(r, "最低", 5)),
             float(pick(r, "收盘", 3))] for _, r in df.iterrows()]


def rows_sina(df):
    cols = list(df.columns)

    def pick(row, name, pos):
        return row[name] if name in cols else row.iloc[pos]

    return [[str(pick(r, "date", 0))[:10],
             float(pick(r, "open", 1)),
             float(pick(r, "high", 2)),
             float(pick(r, "low", 3)),
             float(pick(r, "close", 4))] for _, r in df.iterrows()]


out = {}
for code in codes:
    try:
        df = ak.stock_zh_a_hist(symbol=code, period="daily",
                                start_date=start, end_date=end, adjust="")
        rows = rows_em(df)
        if not rows:
            raise ValueError("empty")
        out[code] = rows
    except Exception as em_err:  # noqa: BLE001
        try:
            df = ak.stock_zh_a_daily(symbol=sina_symbol(code),
                                     start_date=start, end_date=end, adjust="")
            rows = rows_sina(df)
            if not rows:
                raise ValueError("empty")
            out[code] = rows
        except Exception as sina_err:  # noqa: BLE001
            out[code] = {"error": "em: %s | sina: %s"
                         % (str(em_err)[:120], str(sina_err)[:120])}
print(json.dumps(out))
"""


def _load_calendar():
    try:
        return load_json(CALENDAR_PATH).get("days", [])
    except Exception:
        return []


def _next_trading_day(dstr, days):
    for x in days:
        if x > dstr:
            return x
    d = date.fromisoformat(dstr) + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.isoformat()


def _load_winrate_state():
    try:
        st = load_json(WINRATE_STATE_PATH)
        if isinstance(st, dict) and st.get("version") == 1:
            return st
    except Exception:
        pass
    return {"version": 1, "orders": {}, "processed_buy_dates": [], "shadow": []}


def _save_winrate_state(state):
    os.makedirs(OUT_DIR, exist_ok=True)
    state["updated_at"] = datetime.now(tz=CST).isoformat(timespec="seconds")
    tmp = WINRATE_STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, WINRATE_STATE_PATH)


def _order_date(o):
    ts = o.get("createdAt")
    if ts:
        return datetime.fromtimestamp(ts / 1000, tz=CST).date().isoformat()
    return None


def _ingest_orders(state, orders):
    store = state.setdefault("orders", {})
    for o in orders or []:
        oid = o.get("id")
        if not oid:
            continue
        store[oid] = {
            "id": oid,
            "symbol": o.get("symbol"),
            "name": o.get("name"),
            "side": o.get("side"),
            "quantity": o.get("quantity") or 0,
            "status": o.get("status"),
            "date": _order_date(o),
            "created_ms": o.get("createdAt") or 0,
            "fill_price": o.get("fillPrice"),
            "amount": o.get("amount"),
            "fees_total": (o.get("fees") or {}).get("total") or 0.0,
            "realized": o.get("realizedProfit"),
        }


def _bought_trades(state):
    """FIFO-match filled sells to buy lots.

    Returns (closed, open_lots). closed: one entry per filled sell order
    with cost (matched buy cost incl. buy fees), proceeds (sell amount
    minus sell fees), realized (GameTrader's realizedProfit when present,
    else proceeds - cost) and return_pct = realized / cost.
    """
    filled = [o for o in state["orders"].values() if o["status"] == "filled"]
    filled.sort(key=lambda o: (o["created_ms"], o["id"]))
    lots = {}  # symbol -> [{qty_left, unit_cost, date}]
    closed = []
    for o in filled:
        sym = o["symbol"]
        qty = o["quantity"]
        if qty <= 0 or o["amount"] is None:
            continue
        if o["side"] == "buy":
            lots.setdefault(sym, []).append({
                "qty_left": qty,
                "unit_cost": (o["amount"] + o["fees_total"]) / qty,
                "date": o["date"],
            })
        elif o["side"] == "sell":
            need = qty
            cost = 0.0
            buy_dates = []
            sym_lots = lots.get(sym, [])
            while need > 0 and sym_lots:
                lot = sym_lots[0]
                take = min(need, lot["qty_left"])
                cost += take * lot["unit_cost"]
                buy_dates.append(lot["date"])
                lot["qty_left"] -= take
                need -= take
                if lot["qty_left"] <= 0:
                    sym_lots.pop(0)
            proceeds = o["amount"] - o["fees_total"]
            realized = o["realized"] if o["realized"] is not None else proceeds - cost
            closed.append({
                "symbol": sym, "name": o["name"],
                "buy_date": buy_dates[0] if buy_dates else None,
                "sell_date": o["date"], "qty": qty,
                "cost": round(cost, 2), "proceeds": round(proceeds, 2),
                "realized": round(realized, 2),
                "return_pct": (realized / cost * 100) if cost > 0 else None,
                "unmatched_qty": need,
            })
    open_lots = {}
    for sym, sym_lots in lots.items():
        q = sum(l["qty_left"] for l in sym_lots)
        if q > 0:
            open_lots[sym] = {
                "qty": q,
                "cost": sum(l["qty_left"] * l["unit_cost"] for l in sym_lots),
            }
    return closed, open_lots


def _parse_tencent_quote(text, code):
    """Parse one qt.gtimg.cn quote line -> (date_str, (o, h, l, c)) or None.

    Fields (split by '~'): 3=current/close, 5=open, 30=datetime
    YYYYMMDDHHMMSS, 33=high, 34=low. Only today's bar is available.
    """
    try:
        body = text.split('"')[1]
        f = body.split("~")
        if len(f) < 35 or f[2] != code:
            return None
        dt = f[30]
        dstr = "%s-%s-%s" % (dt[0:4], dt[4:6], dt[6:8])
        o, h, l, c = float(f[5]), float(f[33]), float(f[34]), float(f[3])
        if min(o, h, l, c) <= 0:
            return None
        return dstr, (o, h, l, c)
    except Exception:
        return None


def _tencent_today_bar(code):
    """Fetch today's OHLC bar from Tencent quotes; None on any failure."""
    import urllib.request
    if code.startswith(("6", "9")):
        sym = "sh" + code
    elif code.startswith(("4", "8")):
        sym = "bj" + code
    else:
        sym = "sz" + code
    try:
        req = urllib.request.Request(
            "https://qt.gtimg.cn/q=" + sym,
            headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            text = resp.read().decode("gbk", "ignore")
        return _parse_tencent_quote(text, code)
    except Exception as e:
        print("# tencent bars fallback failed for %s: %s" % (code, e),
              file=sys.stderr)
        return None


def _fetch_bars(codes, start_date, end_date):
    """Return {code: {date: (open, high, low, close)}} for [start, end].

    Per-code JSON cache under OUT_DIR/bars_cache; missing ranges are
    fetched with akshare (uzi-venv) in one subprocess. In fixture mode
    bars come from REVIEW_BARS_FIXTURE. Fetch failures degrade to
    cache-only and never raise.
    """
    codes = sorted(set(codes))
    if not codes:
        return {}
    if BARS_FIXTURE is not None:
        out = {}
        for code in codes:
            rows = {}
            for row in BARS_FIXTURE.get(code, []):
                dstr = str(row[0])[:10]
                if start_date <= dstr <= end_date:
                    rows[dstr] = (float(row[1]), float(row[2]),
                                  float(row[3]), float(row[4]))
            out[code] = rows
        return out
    os.makedirs(BARS_CACHE_DIR, exist_ok=True)
    out = {}
    caches = {}
    need = []
    for code in codes:
        cache = {"bars": {}, "through": None}
        try:
            cache = load_json(os.path.join(BARS_CACHE_DIR, "%s.json" % code))
        except Exception:
            pass
        caches[code] = cache
        out[code] = {d: tuple(v) for d, v in cache.get("bars", {}).items()
                     if start_date <= d <= end_date}
        if (cache.get("through") or "") < end_date:
            need.append(code)
    if need:
        fetch_start = min([start_date] +
                          [caches[c].get("through") or start_date for c in need])
        fetched = {}
        try:
            venv_py = os.path.join(HOME, "workspace/uzi-venv/bin/python")
            res = subprocess.run(
                [venv_py, "-c", _BARS_FETCH_SCRIPT, ",".join(need),
                 fetch_start, end_date],
                capture_output=True, text=True, timeout=180)
            if res.returncode == 0:
                fetched = json.loads(res.stdout)
            else:
                print("# bars fetch failed: %s" % res.stderr[:200], file=sys.stderr)
        except Exception as e:
            print("# bars fetch failed: %s" % e, file=sys.stderr)
        for code in need:
            rows = fetched.get(code)
            if isinstance(rows, list):
                cache = caches[code]
                for row in rows:
                    cache.setdefault("bars", {})[str(row[0])[:10]] = [
                        row[1], row[2], row[3], row[4]]
                cache["through"] = end_date
                with open(os.path.join(BARS_CACHE_DIR, "%s.json" % code),
                          "w", encoding="utf-8") as f:
                    json.dump(cache, f, ensure_ascii=False)
                for row in rows:
                    dstr = str(row[0])[:10]
                    if start_date <= dstr <= end_date:
                        out[code][dstr] = (float(row[1]), float(row[2]),
                                           float(row[3]), float(row[4]))
            elif isinstance(rows, dict):
                print("# bars fetch error for %s: %s"
                      % (code, rows.get("error")), file=sys.stderr)
        # Tencent fallback (2026-12-10): akshare/Eastmoney rate limits can
        # leave today's bar missing, which stalls hybrid shadow exits.
        # Tencent quotes carry today's OHLC; use it only when the quote
        # date is exactly end_date, and persist it into the bars cache.
        for code in need:
            if end_date in out[code]:
                continue
            got = _tencent_today_bar(code)
            if not got or got[0] != end_date:
                continue
            bar = got[1]
            out[code][end_date] = bar
            cache = caches[code]
            cache.setdefault("bars", {})[end_date] = list(bar)
            cache["through"] = end_date
            try:
                with open(os.path.join(BARS_CACHE_DIR, "%s.json" % code),
                          "w", encoding="utf-8") as f:
                    json.dump(cache, f, ensure_ascii=False)
            except Exception as e:
                print("# tencent bars cache write failed for %s: %s"
                      % (code, e), file=sys.stderr)
    return out


def _sized_shares(score, equity, price):
    """Mirror lib.a_share_swing.position_for_score lot sizing (tiers as of
    2026-12-06: score >= 80 single-stock 40%, 65-79 single-stock 30%)."""
    if not price or price <= 0 or not equity or equity <= 0:
        return 0
    single_pct = 40 if score >= 80 else 30
    amount = round(equity * single_pct / 100.0, 2)
    return int(amount // (price * 100)) * 100


def _process_new_skips(state, today, me):
    """Record skipped qualifiers for every unprocessed buy date up to
    today (catch-up: a missed review day does not lose skips)."""
    import glob
    days = _load_calendar()
    processed = set(state.get("processed_buy_dates", []))
    base_capital = me.get("contributedCapital") or 10000.0
    for ev_path in sorted(glob.glob(os.path.join(TOP10_DIR, "evening_*.json"))):
        base = os.path.basename(ev_path)
        try:
            ev_date = "%s-%s-%s" % (base[8:12], base[12:14], base[14:16])
            date.fromisoformat(ev_date)
        except Exception:
            continue
        if ev_date >= today:
            continue
        buy_date = _next_trading_day(ev_date, days)
        if buy_date > today or buy_date in processed:
            continue
        try:
            ev = load_json(ev_path)
        except Exception:
            continue
        qualifiers = [r for r in ev.get("results", [])
                      if r.get("score") is not None and r["score"] > MIN_SCORE]
        qualifiers.sort(key=lambda r: -r["score"])
        if qualifiers:
            _record_skips(state, ev_date, buy_date, qualifiers, base_capital)
        processed.add(buy_date)
    state["processed_buy_dates"] = sorted(processed)


def _record_skips(state, ev_date, buy_date, qualifiers, base_capital):
    """Shadow-record the qualifiers buy_open.py did not buy on buy_date.

    Bought set comes from filled buy orders dated buy_date (authoritative).
    Skip reasons are classified by re-simulating buy_open.py's buy loop in
    score order (slots -> already held -> sold this morning -> pending ->
    sizing/cash), with cash/equity at the buy phase reconstructed from the
    accumulated order history and the morning log's sells.
    """
    orders = list(state["orders"].values())
    filled = [o for o in orders if o["status"] == "filled"]
    buys_today = [o for o in filled if o["side"] == "buy" and o["date"] == buy_date]
    bought_syms = {o["symbol"] for o in buys_today}
    morning = {}
    try:
        morning = load_json(os.path.join(
            OUT_DIR, "morning_%s.json" % buy_date.replace("-", "")))
    except Exception:
        morning = {}
    morning_sells = [s for s in (morning or {}).get("sells", []) if s.get("placed")]
    morning_sell_ids = {s.get("order_id") for s in morning_sells}
    morning_sold_syms = {s.get("symbol") for s in morning_sells}
    # Open lots before buy_date's buys (FIFO quantities), minus morning sells.
    lots = {}
    for o in sorted((o for o in filled if (o["date"] or "") < buy_date),
                    key=lambda o: (o["created_ms"], o["id"])):
        sym = o["symbol"]
        if o["side"] == "buy":
            lots[sym] = lots.get(sym, 0) + o["quantity"]
        elif o["side"] == "sell":
            lots[sym] = lots.get(sym, 0) - o["quantity"]
    for s in morning_sells:
        sym = s.get("symbol")
        lots[sym] = lots.get(sym, 0) - (s.get("qty") or 0)
    holdings_at_buy = {sym for sym, q in lots.items() if q > 0}
    slots = MAX_HOLDINGS - len(holdings_at_buy)
    # Cash at the buy phase: base capital walked through filled orders,
    # with buy_date's morning sells (they precede buys) included.
    cash = base_capital
    for o in filled:
        if (o["date"] or "") < buy_date:
            if o["side"] == "buy":
                cash -= (o["amount"] or 0) + o["fees_total"]
            elif o["side"] == "sell":
                cash += (o["amount"] or 0) - o["fees_total"]
    for o in filled:
        if o["side"] == "sell" and o["date"] == buy_date and o["id"] in morning_sell_ids:
            cash += (o["amount"] or 0) - o["fees_total"]
    codes = [r["code"] for r in qualifiers]
    held_codes = sorted({sym.split(".")[0] for sym in holdings_at_buy})
    bars = _fetch_bars(codes + held_codes, buy_date, buy_date)

    def open_px(code):
        b = bars.get(code, {}).get(buy_date)
        return b[0] if b else None

    equity = cash
    for sym in holdings_at_buy:
        px = open_px(sym.split(".")[0])
        if px:
            equity += lots[sym] * px
    pending_syms = {o["symbol"] for o in orders
                    if o["status"] == "pending" and o["date"] == buy_date}
    existing = {(r["buy_date"], r["code"]) for r in state["shadow"]}
    cash_left = cash
    slots_used = 0
    for r in qualifiers:
        sym = "%s.%s" % (r["code"], r.get("market", "SZ"))
        if sym in bought_syms:
            for o in buys_today:
                if o["symbol"] == sym:
                    cash_left -= (o["amount"] or 0) + o["fees_total"]
            slots_used += 1
            continue
        if (buy_date, r["code"]) in existing:
            continue
        fill = open_px(r["code"])
        cov = r.get("coverage")
        if cov is None or cov < MIN_COVERAGE:
            reason = "low_coverage"
        elif EXCLUDE_ST and r.get("is_st"):
            reason = "st_excluded"
        elif slots - slots_used <= 0:
            reason = "holdings_full"
        elif sym in holdings_at_buy:
            reason = "already_held"
        elif sym in morning_sold_syms:
            reason = "sold_this_morning"
        elif sym in pending_syms:
            reason = "pending_order"
        elif fill is None:
            reason = "other"
        else:
            shares = _sized_shares(r["score"], equity, fill)
            cost = shares * fill
            fees = max(0.0003 * cost, 5.0)
            if shares < 100 or cost + fees > cash_left:
                reason = "unaffordable"
            else:
                reason = "other"
        state["shadow"].append({
            "screen_date": ev_date, "buy_date": buy_date,
            "code": r["code"], "name": r.get("name"),
            "market": r.get("market", "SZ"),
            "score": r["score"], "skip_reason": reason,
            "fill_price": fill,
            "status": "open" if fill is not None else "pending_fill",
            "exit_date": None, "exit_price": None, "exit_reason": None,
            "return_pct": None, "days_held": 0,
            "last_close": None, "last_bar_date": None, "unrealized_pct": None,
        })


def _update_shadow(state, today):
    """Advance open shadow positions with daily bars up to today."""
    rows = [r for r in state["shadow"] if r["status"] in ("open", "pending_fill")]
    if not rows:
        return
    start = min(r["buy_date"] for r in rows)
    bars = _fetch_bars([r["code"] for r in rows], start, today)
    days = _load_calendar()
    for r in rows:
        if r.get("mode") == "hybrid":
            _update_hybrid_shadow_row(r, bars.get(r["code"], {}), days)
            continue
        cb = bars.get(r["code"], {})
        if r["fill_price"] is None:
            b = cb.get(r["buy_date"])
            if b:
                r["fill_price"] = b[0]
                r["status"] = "open"
            else:
                continue
        fill = r["fill_price"]
        stop_px = round(fill * SHADOW_STOP_MULT, 2)
        target_px = round(fill * SHADOW_TARGET_MULT, 2)
        morning_px = round(fill * SHADOW_MORNING_MULT, 2)
        days = sorted(d for d in cb if r["buy_date"] < d <= today)
        exit_info = None
        for i, dstr in enumerate(days, start=1):
            o, h, l, c = cb[dstr]
            if i == 1 and o >= morning_px - 1e-9:
                exit_info = (dstr, o, "morning_sell", i)
                break
            if l <= stop_px + 1e-9:
                exit_info = (dstr, stop_px, "stop", i)
                break
            if h >= target_px - 1e-9:
                exit_info = (dstr, target_px, "target", i)
                break
            if i == SHADOW_TIME_STOP_DAYS:
                exit_info = (dstr, c, "time_stop", i)
                break
        if exit_info:
            dstr, px, why, i = exit_info
            r["status"] = "closed"
            r["exit_date"] = dstr
            r["exit_price"] = px
            r["exit_reason"] = why
            r["return_pct"] = round((px / fill - 1) * 100, 2)
            r["days_held"] = i
            r["last_close"] = cb[dstr][3]
            r["last_bar_date"] = dstr
            r["unrealized_pct"] = None
        else:
            r["days_held"] = len(days)
            last = days[-1] if days else (
                r["buy_date"] if r["buy_date"] in cb else None)
            if last:
                r["last_close"] = cb[last][3]
                r["last_bar_date"] = last
                r["unrealized_pct"] = round((cb[last][3] / fill - 1) * 100, 2)


SKIPPED_CSV_HEADER = ["screen_date", "buy_date", "code", "name", "market",
                      "score", "skip_reason", "fill_price", "status",
                      "exit_date", "exit_price", "exit_reason", "return_pct",
                      "days_held", "last_close", "unrealized_pct",
                      "stop", "target", "mode"]


# ---------------------------------------------------------------------------
# Hybrid shadow tracking (2026-12-07): skipped qualifiers (score > 65,
# not bought) are shadow-tracked under the hybrid exit rules using the
# per-stock stop/target stored in the afternoon trace. Hypothetical
# fill = the decision-time quote (fallback panel price, then buy-day
# close). Exit on the next trading day only: low <= stop -> stop exit
# at the stop price; high >= target -> target exit; otherwise
# close-exit at that day's close. Same-day stop+target counts the
# stop first. No fees/slippage (slightly optimistic, noted in review).
# ---------------------------------------------------------------------------

HYBRID_SHADOW_REASONS = {"unaffordable", "slots_full", "scored_too_late",
                         "fill_outside_levels", "api_error", "low_coverage",
                         "st_excluded", "levels_missing", "star_min_lot"}


def _process_hybrid_skips(state, today):
    """Shadow-record skipped >65 qualifiers from afternoon traces."""
    import glob
    days = _load_calendar()
    processed = set(state.get("processed_hybrid_dates", []))
    existing = {(r["buy_date"], r["code"]) for r in state["shadow"]}
    for path in sorted(glob.glob(os.path.join(OUT_DIR, "afternoon_mx_2*.json"))):
        try:
            doc = load_json(path)
        except Exception:
            continue
        buy_date = doc.get("date")
        if not buy_date or buy_date > today or buy_date in processed:
            continue
        if doc.get("mode") != "live":
            processed.add(buy_date)  # dry-run traces never create shadows
            continue
        bought = {b.get("code") for b in doc.get("buys", [])}
        for s in doc.get("stocks", []):
            score = s.get("score")
            if score is None or score <= MIN_SCORE:
                continue
            code = s.get("code")
            if code in bought or (buy_date, code) in existing:
                continue
            dec = s.get("decision") or {}
            reason = dec.get("skip_reason") or "other"
            fill = dec.get("quote") or s.get("panel_price")
            state["shadow"].append({
                "screen_date": buy_date, "buy_date": buy_date,
                "code": code, "name": s.get("name"),
                "market": s.get("market", "SZ"),
                "score": score, "skip_reason": reason,
                "fill_price": fill,
                "status": "open" if fill is not None else "pending_fill",
                "exit_date": None, "exit_price": None, "exit_reason": None,
                "return_pct": None, "days_held": 0,
                "last_close": None, "last_bar_date": None,
                "unrealized_pct": None,
                "stop": s.get("stop"), "target": s.get("target"),
                "mode": "hybrid",
            })
        processed.add(buy_date)
    state["processed_hybrid_dates"] = sorted(processed)


def _update_hybrid_shadow_row(r, cb, days):
    """Advance one hybrid shadow row. cb: {date: (o,h,l,c)}."""
    if r["fill_price"] is None:
        b = cb.get(r["buy_date"])
        if b:
            r["fill_price"] = b[3]
            r["status"] = "open"
        else:
            return
    fill = r["fill_price"]
    stop_px, target_px = r.get("stop"), r.get("target")
    exit_day = _next_trading_day(r["buy_date"], days)
    if not cb or exit_day > max(cb):
        # Day-1 bar not available yet (or no bars at all): stay open.
        last = r["buy_date"] if r["buy_date"] in cb else None
        if last:
            r["last_close"] = cb[last][3]
            r["last_bar_date"] = last
            r["unrealized_pct"] = round((cb[last][3] / fill - 1) * 100, 2)
        r["days_held"] = 0
        return
    b = cb.get(exit_day)
    if b is None:
        return
    o, h, l, c = b
    if stop_px is not None and l <= stop_px + 1e-9:
        px, why = stop_px, "stop"
    elif target_px is not None and h >= target_px - 1e-9:
        px, why = target_px, "target"
    else:
        px, why = c, "close_exit"
    r["status"] = "closed"
    r["exit_date"] = exit_day
    r["exit_price"] = px
    r["exit_reason"] = why
    r["return_pct"] = round((px / fill - 1) * 100, 2)
    r["days_held"] = 1
    r["last_close"] = c
    r["last_bar_date"] = exit_day
    r["unrealized_pct"] = None


def _write_skipped_csv(state):
    os.makedirs(OUT_DIR, exist_ok=True)
    rows = sorted(state["shadow"], key=lambda r: (r["buy_date"], r["code"]))
    with open(SKIPPED_CSV_PATH, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(SKIPPED_CSV_HEADER)
        for r in rows:
            w.writerow([r.get(k) for k in SKIPPED_CSV_HEADER])


REASON_CN = {
    "unaffordable": "买不起（仓位上限/现金不足）",
    "low_coverage": "覆盖率<85%（面板数据不全）",
    "st_excluded": "ST股票排除",
    "holdings_full": "持仓已满3只",
    "slots_full": "持仓已满3只",
    "scored_too_late": "分数出得太晚（14:53 后）",
    "fill_outside_levels": "现价已越过止损/目标价",
    "api_error": "接口故障",
    "levels_missing": "止损/目标价缺失",
    "already_held": "已持有",
    "sold_this_morning": "今早刚卖出不回买",
    "pending_order": "有挂单",
    "other": "其他",
}
EXIT_CN = {
    "morning_sell": "次日高开卖出",
    "stop": "止损",
    "target": "止盈目标",
    "close_exit": "次日收盘前卖出",
    "close_exit_backstop": "次日收盘前卖出（兜底）",
    "time_stop": "时间止损",
}


# ---------------------------------------------------------------------------
# MX （妙想） section (2026-12-06; sole leg since 2026-12-22). Reporting only.
# Sizing base / cap is CNY 20,000 (Taro's self-set cap on the 1,000,000
# simulator account). Stop = fill x 0.85, target = fill x 1.25, same as
# the GameTrader leg. Closed-trade win rate is gross (simulator fees
# unconfirmed until the first real fills). Any MX API failure degrades
# to a note.
# ---------------------------------------------------------------------------

def _mx_closed_trades(orders):
    """FIFO-match filled sells to filled buys. Returns (closed, skipped):
    closed = [{code, name, qty, sell_px, realized, date}]."""
    lots = {}
    closed = []
    skipped = 0
    filled = [o for o in orders if o.get("status") == mx_api.STATUS_FILLED]
    filled.sort(key=lambda o: (o.get("date") or "", str(o.get("order_id"))))
    for o in filled:
        if o.get("side") == "buy" and o.get("fill_price") is not None:
            qty = o.get("filled_qty") or o.get("qty") or 0
            if qty > 0:
                lots.setdefault(o["code"], []).append([qty, o["fill_price"]])
        elif o.get("side") == "sell" and o.get("fill_price") is not None:
            qty = o.get("filled_qty") or o.get("qty") or 0
            realized = 0.0
            matched = 0
            queue = lots.get(o["code"], [])
            while qty > 0 and queue:
                lot_qty, lot_px = queue[0]
                take = min(qty, lot_qty)
                realized += (o["fill_price"] - lot_px) * take
                matched += take
                qty -= take
                lot_qty -= take
                if lot_qty == 0:
                    queue.pop(0)
                else:
                    queue[0][0] = lot_qty
            if matched > 0:
                closed.append({"code": o["code"], "name": o.get("name"),
                               "qty": matched, "sell_px": o["fill_price"],
                               "realized": round(realized, 2), "date": o.get("date")})
            else:
                skipped += 1
        else:
            skipped += 1
    return closed, skipped


def _mx_section(today, datestr, hybrid=False):
    lines = ["## 妙想模拟组合"]
    try:
        bal = mx_api.mx_balance()
        pos_doc = mx_api.mx_positions()
        orders = mx_api.mx_orders()
    except Exception as e:
        lines.append("- 妙想数据获取失败：%s" % e)
        lines.append("")
        return lines
    positions = pos_doc["positions"]
    spent, spent_basis = mx_api.spent_yuan(positions)
    state = mx_api.load_json(os.path.join(OUT_DIR, "mx_positions_state.json"),
                             {"buys": [], "sells": []}) or {"buys": [], "sells": []}
    lines.append("- 账户 %s：可用 %s 元，总资产 %s 元；已用额度 %.2f / %.0f 元（%s），持仓市值 %s 元，持仓 %d/3 只" % (
        bal.get("acc_name"), bal.get("avail_yuan"), bal.get("total_yuan"),
        spent, mx_api.MX_CAP, spent_basis, pos_doc.get("pos_value_yuan"),
        len(positions)))
    try:
        quotes = mx_api.tencent_quotes([p["symbol"] for p in positions]) if positions else {}
    except Exception:
        quotes = {}
    d = date.fromisoformat(today)
    days = _load_calendar()
    mx_levels = hc.load_levels("mx") if hybrid else {}
    alerts = []
    rows = []
    for p in positions:
        buy_date, fill_price = mx_api.buy_info_for(p["code"], orders, state)
        fill_price = p.get("cost_price") or fill_price
        q = quotes.get(p["code"])
        close = p.get("cur_price") or (q[0] if q else None)
        day_pct = (q[0] / q[2] - 1) * 100 if q and q[0] and q[2] else None
        avg = p.get("cost_price") or fill_price
        pnl = (close - avg) * p["qty"] if close is not None and avg else None
        pnl_pct = (close / avg - 1) * 100 if close is not None and avg else None
        lv = mx_levels.get(p["code"]) or {}
        if lv:
            buy_date = lv.get("buy_date") or buy_date
            fill_price = lv.get("fill_price") or fill_price
            stop, tp = lv.get("stop"), lv.get("target")
        else:
            stop = round(fill_price * mx_api.STOP_PCT, 2) if fill_price else None
            tp = round(fill_price * mx_api.TARGET_PCT, 2) if fill_price else None
        days_held = (_trading_days_held(buy_date, today, days) if hybrid
                     else (d - date.fromisoformat(buy_date)).days + 1 if buy_date else None)
        rows.append({"symbol": p["symbol"], "name": p.get("name"), "qty": p["qty"],
                     "avg": avg, "close": close, "day_pct": day_pct, "pnl": pnl,
                     "pnl_pct": pnl_pct, "stop": stop, "tp": tp,
                     "days_held": days_held, "buy_date": buy_date,
                     "available": p.get("available")})
        if close is not None and stop and close <= stop:
            alerts.append("%s %s 已触及止损 %.2f（收 %s），应已由妙想监控卖出" % (
                p.get("name"), p["symbol"], stop, close))
        if close is not None and tp and close >= tp:
            alerts.append("%s %s 已触及目标 %.2f（收 %s）%s" % (
                p.get("name"), p["symbol"], tp, close,
                "，应已由妙想监控卖出" if hybrid else "，考虑按计划止盈"))
        if hybrid:
            if buy_date and buy_date < today:
                alerts.append("%s %s 是 %s 买入的，持有超过 1 天仍未卖出（收 %s），明天监控会继续处理" % (
                    p.get("name"), p["symbol"], buy_date, close))
        elif (days_held is not None and days_held >= 10
                and avg and close is not None and close <= avg):
            alerts.append("%s %s 已持有 %s 天且未涨（成本 %s，收 %s），到时间止损线" % (
                p.get("name"), p["symbol"], days_held, avg, close))
    for a in alerts:
        lines.append("- ⚠️ %s" % a)
    if not rows:
        lines.append("- 空仓")
    for h in rows:
        pnl_s = "%+.2f 元（%+.2f%%）" % (h["pnl"], h["pnl_pct"]) if h["pnl"] is not None else "—"
        if h["close"] and h["stop"]:
            dist_stop = "距止损 %.2f 还有 %+.1f%%" % (h["stop"], (h["close"] / h["stop"] - 1) * 100)
        else:
            dist_stop = "—"
        if h["close"] and h["tp"]:
            dist_tp = "距目标 %.2f 还有 %.1f%%" % (h["tp"], (h["tp"] / h["close"] - 1) * 100)
        else:
            dist_tp = "—"
        h_day_s = ("%+.2f%%" % h["day_pct"]) if h["day_pct"] is not None else "—"
        held_s = ("今天买入，明天卖出" if h["days_held"] == 0
                  else "持有 %s 天（%s 买入）" % (h["days_held"], h["buy_date"]))
        lines.append(
            "- %s %s：%s 股，成本 %.2f，收 %s（%s），浮盈亏 %s；%s，%s；%s，可卖 %s 股"
            % (h["name"], h["symbol"], h["qty"], h["avg"] or 0, h["close"], h_day_s,
               pnl_s, dist_stop, dist_tp, held_s, h["available"])
        )
    if hybrid:
        try:
            afternoon_mx = load_json(os.path.join(OUT_DIR, "afternoon_mx_%s.json" % datestr))
        except Exception:
            afternoon_mx = {}
        lines.append("- 妙想买入开关：%s" % (
            "开" if mx_api.mx_hybrid_enabled() else "关（端点复测已通过，等主控开启；关时只记录不下单）"))
        # Today's exits/buys/skips are in the main hybrid sections above
        # (MX trace); not repeated here.
    else:
        try:
            morning = load_json(os.path.join(OUT_DIR, "morning_mx_%s.json" % datestr))
        except Exception:
            morning = {}
        m_sells = (morning or {}).get("sells", [])
        m_buys = (morning or {}).get("buys", [])
        m_skipped = (morning or {}).get("skipped", [])
        if not m_sells and not m_buys and not m_skipped:
            lines.append("- 今天早上无妙想买卖操作（无 morning_mx 日志）")
        for s in m_sells:
            lines.append("- 卖出 %s %s：%s 股，成本 %s，开盘 %s（阈值 %s），%s，订单 %s" % (
                s.get("name"), s.get("symbol"), s.get("qty"), s.get("fill"),
                s.get("open"), s.get("threshold"), s.get("status"), s.get("order_id")))
        for b in m_buys:
            lines.append("- 买入 %s %s：%s 股 @ ~%s，分数 %s，预估 %s 元，%s，订单 %s" % (
                b.get("name"), b.get("symbol"), b.get("shares"), b.get("est_price"),
                b.get("score"), b.get("est_cost"), b.get("status"), b.get("order_id")))
        for s in m_skipped:
            lines.append("- 跳过 %s：%s" % (s.get("symbol"), s.get("reason")))
    stop_log_path = os.path.join(OUT_DIR, "mx_stop_log_%s.md" % datestr)
    if os.path.exists(stop_log_path):
        with open(stop_log_path, encoding="utf-8") as f:
            stop_lines = [ln.strip() for ln in f
                          if ln.strip() and not ln.startswith("#")]
        if stop_lines:
            lines.append("- 妙想止损监控今日记录：")
            lines.extend("  " + ln for ln in stop_lines)
    closed, skipped_n = _mx_closed_trades(orders)
    if closed:
        wins = sum(1 for c in closed if c["realized"] > 0)
        total = round(sum(c["realized"] for c in closed), 2)
        lines.append("- 妙想已平仓 %d 笔，胜率 %.1f%%，累计已实现 %+.2f 元（未计费用，模拟盘费用待首次成交确认）" % (
            len(closed), wins / len(closed) * 100, total))
        name_by_code = {p["code"]: p.get("name") for p in positions}
        for r in state.get("buys", []):
            name_by_code.setdefault(r.get("code"), r.get("name"))
        for c in closed[-5:]:
            lines.append("  - %s %s：%s 股 @ %s，已实现 %+.2f 元（%s）" % (
                c["name"] or name_by_code.get(c["code"]) or c["code"], c["code"],
                c["qty"], c["sell_px"], c["realized"], c["date"]))
    else:
        lines.append("- 妙想已平仓：暂无")
    if skipped_n:
        lines.append("- 注：%d 笔已成交委托未能匹配买卖方向/价格，未计入胜率" % skipped_n)
    lines.append("")
    return lines


def _winrate_section(today, me):
    """Update win-rate state and return the review lines for the section."""
    try:
        state = _load_winrate_state()  # historical GT orders already in state; no new ingest (GT removed 2026-12-22)
        _process_new_skips(state, today, me or {})
        _process_hybrid_skips(state, today)
        _update_shadow(state, today)
        _save_winrate_state(state)
        _write_skipped_csv(state)
    except Exception as e:
        print("# winrate update failed: %s" % e, file=sys.stderr)
        return ["## 胜率", "- 胜率统计更新失败：%s（不影响其余复盘）" % e, ""]
    closed, _open_lots = _bought_trades(state)
    shadow = state["shadow"]
    s_closed = [r for r in shadow if r["status"] == "closed"]
    s_open = [r for r in shadow if r["status"] in ("open", "pending_fill")]
    WINRATE_INFO["summary"] = "skipped ledger: %s (%d tracked, %d closed)" % (
        SKIPPED_CSV_PATH, len(shadow), len(s_closed))
    lines = ["## 胜率"]
    if closed:
        wins = sum(1 for t in closed if (t["return_pct"] or 0) > 0)
        losses = sum(1 for t in closed if (t["return_pct"] or 0) < 0)
        rets = [t["return_pct"] for t in closed if t["return_pct"] is not None]
        avg = sum(rets) / len(rets) if rets else 0.0
        total_real = sum(t["realized"] for t in closed)
        lines.append(
            "- 已买入交易（历史 GameTrader，已平仓 %d 笔）：胜率 %.1f%%（%d 胜 / %d 负），平均实现收益 %+.2f%%，累计实现 %+.2f 元"
            % (len(closed), wins / len(closed) * 100, wins, losses, avg, total_real))
        for t in closed[-5:]:
            lines.append(
                "  - %s %s：%s 买入 → %s 卖出，%s 股，实现 %+.2f 元（%+.2f%%）"
                % (t["name"], t["symbol"], t["buy_date"], t["sell_date"],
                   t["qty"], t["realized"], t["return_pct"] or 0.0))
    else:
        lines.append("- 已买入交易：暂无已平仓交易")
    if shadow:
        if s_closed:
            wins = sum(1 for r in s_closed if (r["return_pct"] or 0) > 0)
            losses = sum(1 for r in s_closed if (r["return_pct"] or 0) < 0)
            avg = sum(r["return_pct"] for r in s_closed) / len(s_closed)
            lines.append(
                "- 被跳过的合格票影子跟踪（共 %d 只，已平仓 %d 只）：假设胜率 %.1f%%（%d 胜 / %d 负），平均假设收益 %+.2f%%"
                % (len(shadow), len(s_closed), wins / len(s_closed) * 100,
                   wins, losses, avg))
        else:
            lines.append(
                "- 被跳过的合格票影子跟踪（共 %d 只，已平仓 0 只）：暂无已平仓的影子仓位"
                % len(shadow))
        for r in s_closed[-5:]:
            lines.append(
                "  - %s %s：%s 跳过（%s，%s 分），假设成本 %.2f，%s %s @ %.2f，假设收益 %+.2f%%"
                % (r["name"], r["code"], r["buy_date"],
                   REASON_CN.get(r["skip_reason"], r["skip_reason"]), r["score"],
                   r["fill_price"], r["exit_date"],
                   EXIT_CN.get(r["exit_reason"], r["exit_reason"]),
                   r["exit_price"], r["return_pct"]))
    else:
        lines.append("- 被跳过的合格票影子跟踪：暂无（尚无 >65 分被跳过的票）")
    if s_open:
        lines.append("- 影子持仓中（%d 只）：" % len(s_open))
        for r in s_open:
            if r["status"] == "pending_fill":
                lines.append(
                    "  - %s %s：%s 跳过（%s，%s 分），假设成本待定价（日线未取到）"
                    % (r["name"], r["code"], r["buy_date"],
                       REASON_CN.get(r["skip_reason"], r["skip_reason"]),
                       r["score"]))
            else:
                s_stop = r.get("stop") or round(r["fill_price"] * SHADOW_STOP_MULT, 2)
                s_target = r.get("target") or round(r["fill_price"] * SHADOW_TARGET_MULT, 2)
                lines.append(
                    "  - %s %s：假设成本 %.2f（%s 跳过，%s，%s 分），最近收盘 %s（浮动 %+.2f%%），已持有 %d 个交易日，止损 %.2f / 目标 %.2f"
                    % (r["name"], r["code"], r["fill_price"], r["buy_date"],
                       REASON_CN.get(r["skip_reason"], r["skip_reason"]),
                       r["score"], r["last_close"], r["unrealized_pct"] or 0.0,
                       r["days_held"], s_stop, s_target))
    lines.append(
        "- 影子假设：波段版（12-07 前）假设成交价=跳过当日开盘价，次日高开/止损×0.85/目标×1.25/10 日时间止损；混合版（12-07 起）假设成交价=下午决定时的现价，次日盘中跌破其 UZI 止损价按止损价卖、涨过目标价按目标价卖、都没碰到按次日收盘价卖，同日双触按止损（保守）；均不计费用与跳空滑点（略偏乐观）。明细见 skipped_ledger.csv。")
    lines.append("")
    return lines


def _trading_days_held(buy_date, today, days):
    """Trading days from buy_date (exclusive) to today (inclusive)."""
    if not buy_date:
        return None
    if days:
        return sum(1 for x in days if buy_date < x <= today)
    return (date.fromisoformat(today) - date.fromisoformat(buy_date)).days


def _load_afternoon(datestr):
    # MX trace is canonical since 2026-12-22; afternoon_*.json is the
    # historical GameTrader trace, read only for past dates.
    for name in ("afternoon_mx_%s.json" % datestr,
                 "afternoon_%s.json" % datestr):
        try:
            return load_json(os.path.join(OUT_DIR, name))
        except Exception:
            continue
    return None


def _hybrid_exits(today, datestr, afternoon):
    """Today's MX exits: exits file (authoritative) + afternoon-trace
    sweep exits not yet confirmed there."""
    exits = list(hc.load_exits("mx", datestr))
    seen = {str(e.get("order_id")) for e in exits if e.get("order_id") is not None}
    for e in (afternoon or {}).get("exits", []):
        oid = e.get("order_id")
        if oid is not None and str(oid) in seen:
            continue
        if e.get("status") in ("filled", "submitted_unconfirmed"):
            exits.append(e)
    return exits


def _legacy_morning_section(datestr):
    """Swing-era morning buys/sells section (pre-hybrid dates only)."""
    lines = ["## 早上买卖（开盘市价单）"]
    try:
        morning = load_json(os.path.join(OUT_DIR, "morning_%s.json" % datestr))
    except Exception:
        morning = {}
    m_sells = (morning or {}).get("sells", [])
    m_buys = (morning or {}).get("buys", [])
    m_skipped = (morning or {}).get("skipped", [])
    if not m_sells and not m_buys and not m_skipped:
        lines.append("- 今天早上无买卖操作（无 morning 日志）")
    for s in m_sells:
        lines.append("- 卖出 %s %s：%s 股，成本 %s，开盘 %s（阈值 %s），%s，订单 %s" % (
            s.get("name"), s.get("symbol"), s.get("qty"), s.get("fill"),
            s.get("open"), s.get("threshold"), s.get("status"), s.get("order_id")))
    for b in m_buys:
        lines.append("- 买入 %s %s：%s 股 @ ~%s，分数 %s，预估 %s 元，%s，订单 %s" % (
            b.get("name"), b.get("symbol"), b.get("shares"), b.get("est_price"),
            b.get("score"), b.get("est_cost"), b.get("status"), b.get("order_id")))
    for s in m_skipped:
        lines.append("- 跳过 %s：%s" % (s.get("symbol"), s.get("reason")))
    stop_log_path = os.path.join(OUT_DIR, "stop_log_%s.md" % datestr)
    if os.path.exists(stop_log_path):
        with open(stop_log_path, encoding="utf-8") as f:
            stop_lines = [ln.strip() for ln in f
                          if ln.strip() and not ln.startswith("#")]
        if stop_lines:
            lines.append("- 止损监控今日记录：")
            lines.extend("  " + ln for ln in stop_lines)
    lines.append("")
    return lines


def main():
    today = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    d = date.fromisoformat(today)
    datestr = d.strftime("%Y%m%d")

    # Calendar-first trading-day check.
    days = _load_calendar()
    if days and today <= days[-1]:
        trading = today in days
    else:
        trading = d.weekday() < 5
    if not trading:
        print("NON_TRADING_DAY %s" % today)
        return 0
    me = {}  # GameTrader removed 2026-12-22; MX section reads its own account

    # Hybrid detection: today's afternoon trace (driver finishes ~15:00;
    # wait briefly if the screen ran but the trace is not there yet).
    afternoon = _load_afternoon(datestr)
    if afternoon is None and today == date.today().isoformat() and os.path.exists(
            os.path.join(TOP10_DIR, "screen_%s.json" % datestr)):
        for _ in range(10):
            time.sleep(30)
            afternoon = _load_afternoon(datestr)
            if afternoon is not None:
                break
    hybrid = afternoon is not None
    afternoon_missing = (not hybrid and os.path.exists(
        os.path.join(TOP10_DIR, "screen_%s.json" % datestr))
        and not os.path.exists(os.path.join(TOP10_DIR, "evening_%s.json" % datestr)))

    # Score rows: hybrid mode reads the afternoon trace stocks; legacy
    # mode reads the evening pool (screen file + evening UZI results,
    # cache as fallback).
    score_rows = []
    if hybrid:
        quotes = {}
        try:
            quotes = hc.tencent_quotes(
                ["%s.%s" % (s["code"], s.get("market", "SZ"))
                 for s in afternoon.get("stocks", [])])
        except Exception:  # noqa: BLE001
            quotes = {}
        bought = {b.get("code"): b for b in afternoon.get("buys", [])
                  if b.get("status") == "filled"}
        for s in afternoon.get("stocks", []):
            close = day_pct = None
            q = quotes.get(s["code"])
            if q:
                close = q[0]
                day_pct = (q[0] / q[2] - 1) * 100 if q[2] else None
            score_rows.append({
                "code": s["code"], "name": s.get("name"), "score": s.get("score"),
                "bulls": s.get("bulls"), "bears": s.get("bears"),
                "coverage": s.get("coverage"),
                "close": close, "day_pct": day_pct,
                "held": s["code"] in bought,
                "buy_price": (bought.get(s["code"]) or {}).get("fill_price"),
            })
    else:
        pool = []
        screen_path = os.path.join(TOP10_DIR, "screen_%s.json" % datestr)
        if os.path.exists(screen_path):
            pool = load_json(screen_path).get("top10", [])
        ev_by_code = {}
        ev_path = os.path.join(TOP10_DIR, "evening_%s.json" % datestr)
        wait_for_evening(ev_path, screen_path)
        if os.path.exists(ev_path):
            ev_doc = load_json(ev_path)
            gen_date = str(ev_doc.get("generated_at_cst", ""))[:10]
            if ev_doc.get("date") == today or gen_date == today:
                for r in ev_doc.get("results", []):
                    ev_by_code[r["code"]] = r
            else:
                print("# evening file %s is not for %s (date=%s); ignoring"
                      % (ev_path, today, ev_doc.get("date")), file=sys.stderr)
        try:
            legacy_quotes = hc.tencent_quotes(
                ["%s.%s" % (i["code"], i.get("market", "SZ")) for i in pool])
        except Exception:
            legacy_quotes = {}
        for item in pool:
            code = item["code"]
            market = item.get("market", "SZ")
            ticker = "%s.%s" % (code, market)
            cache = os.path.join(CACHE_DIR, "%s.%s" % (code, market))
            ev = ev_by_code.get(code, {})
            score = ev.get("score")
            bulls = ev.get("bulls")
            bears = ev.get("bears")
            coverage = ev.get("coverage")
            if score is None:
                synth_path = os.path.join(cache, "synthesis.json")
                if _mtime_cst_date(synth_path) == today:
                    try:
                        s = load_json(synth_path)
                        score = s.get("overall_score")
                    except Exception:
                        pass
            if bulls is None or bears is None:
                panel_path = os.path.join(cache, "panel.json")
                if _mtime_cst_date(panel_path) == today:
                    try:
                        p = load_json(panel_path)
                        bulls, bears = count_signals(p)
                    except Exception:
                        pass
            if coverage is None:
                raw_path = os.path.join(cache, "raw_data.json")
                if _mtime_cst_date(raw_path) == today:
                    try:
                        raw = load_json(raw_path)
                        coverage = raw.get("_integrity", {}).get("coverage_pct")
                    except Exception:
                        pass
            close = day_pct = None
            q = legacy_quotes.get(code)
            if q:
                close = q[0]
                day_pct = (q[0] / q[2] - 1) * 100 if q[2] else None
            score_rows.append({
                "code": code, "name": item.get("name"), "score": score,
                "bulls": bulls, "bears": bears, "coverage": coverage,
                "close": close, "day_pct": day_pct,
                "held": False,
                "buy_price": None,
            })

    mx_calls = None
    try:
        stats = load_json(os.path.join(CACHE_DIR, "_global/source_stats.json"))
        mx_calls = sum(
            r.get("lanes", {}).get("mx", {}).get("calls", 0)
            for r in stats.get("runs", [])
            if str(r.get("finished_at", ""))[:10] == today
        )
    except Exception:
        pass

    # Ledger column "morning_score" is kept for continuity (the file already
    # exists with that header); since 2026-12-04 it holds the EVENING panel
    # score for the day's screened pool, not a morning score.
    ledger_path = os.path.join(OUT_DIR, "score_ledger.csv")
    os.makedirs(OUT_DIR, exist_ok=True)
    seen = set()
    if os.path.exists(ledger_path):
        with open(ledger_path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                seen.add((row["date"], row["code"]))
    # Only ledger rows with a real score: a missing score means the evening
    # run had not produced one, and writing a blank/stale row would block
    # the correct row later via the (date, code) dedupe.
    new_rows = [r for r in score_rows
                if (today, r["code"]) not in seen and r["score"] is not None]
    write_header = not os.path.exists(ledger_path)
    with open(ledger_path, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if write_header:
            w.writerow(["date", "code", "name", "morning_score", "bulls", "bears",
                        "coverage_pct", "close", "day_change_pct", "held", "buy_price"])
        for r in new_rows:
            w.writerow([today, r["code"], r["name"], r["score"], r["bulls"], r["bears"],
                        r["coverage"], r["close"], r["day_pct"], int(r["held"]),
                        r["buy_price"]])

    lines = ["# 每日复盘 %s" % today, ""]
    if afternoon_missing:
        lines.append("- ⚠️ 今天有筛选记录但没有下午运行记录（afternoon_mx_%s.json 缺失）：下午流程可能未运行或中途失败，请检查 logs/afternoon_%s.log；以下按旧版式整理。" % (datestr, datestr))
        lines.append("")
    if hybrid:
        lines.append("## 今日卖出（昨天买入的，今天卖出）")
        exits = _hybrid_exits(today, datestr, afternoon)
        if not exits:
            lines.append("- 无（昨天没有买入，或已全部卖完）")
        for e in exits:
            pnl = e.get("pnl")
            entry, exit_px = e.get("entry_price"), e.get("exit_price")
            pct = ((exit_px / entry - 1) * 100) if entry and exit_px else None
            pnl_s = ("%+.2f 元（%+.2f%%）" % (pnl, pct)) if pnl is not None and pct is not None else "—"
            lines.append(
                "- %s %s：%s 买入 @ %s → 今天 %s @ %s × %s 股，盈亏 %s，持有 1 天，状态 %s，订单 %s"
                % (e.get("name"), e.get("symbol"), e.get("buy_date"), entry,
                   EXIT_CN.get(e.get("reason"), e.get("reason"))
                   + ("（跳空）" if e.get("gap") else ""),
                   exit_px, e.get("exit_qty"), pnl_s, e.get("status"),
                   e.get("order_id")))
        lines.append("")
        lines.append("## 下午买入（今天买的，明天卖）")
        buys = afternoon.get("buys", [])
        if not buys:
            lines.append("- 无买入")
        close_by_code = {r["code"]: r["close"] for r in score_rows}
        for b in buys:
            close = close_by_code.get(b["code"])
            dist = "—"
            if close and b.get("stop") and b.get("target"):
                dist = ("收 %s，距止损 %s 还有 %+.1f%%，距目标 %s 还有 %.1f%%"
                        % (close, b["stop"], (close / b["stop"] - 1) * 100,
                           b["target"], (b["target"] / close - 1) * 100))
            lines.append(
                "- %s %s：分数 %s，覆盖率 %s%%，成交 %s × %s 股（%s）；止损 %s（%s），目标 %s（%s）；%s"
                % (b.get("name"), b.get("symbol"), b.get("score"), b.get("coverage"),
                   b.get("fill_price"), b.get("fill_qty"), b.get("status"),
                   b.get("stop"), b.get("stop_source"), b.get("target"),
                   b.get("target_source"), dist))
        skips = afternoon.get("skips", [])
        for s in skips:
            lines.append("- 跳过 %s %s（%s 分）：%s" % (
                s.get("name"), s.get("code"), s.get("score"),
                REASON_CN.get(s.get("reason"), s.get("reason"))))
        lines.append("")
    if not hybrid:
        lines.extend(_legacy_morning_section(datestr))
    try:
        lines.extend(_mx_section(today, datestr, hybrid=hybrid))
    except Exception as e:
        lines.append("## 妙想模拟组合")
        lines.append("- 妙想数据获取失败：%s" % e)
        lines.append("")
    lines.extend(_winrate_section(today, me))
    if hybrid:
        lines.append("## 下午分数 vs 今天涨跌（筛选前十）")
        lines.append("- 注：分数为今天下午 14:30 后跑出（用的是盘中未收盘数据），与今天涨跌为同期对照；真正的检验是明天的卖出结果，看明日复盘。")
    else:
        lines.append("## 傍晚分数 vs 今天涨跌（筛选前十）")
        lines.append("- 注：分数为傍晚跑出，已含今日收盘数据，与当日涨跌为同期对照，非预测检验。")
    if not score_rows:
        lines.append("- 今天无筛选结果" if hybrid else "- 今晚无筛选结果")
    for r in score_rows:
        mark = "【持有】" if r["held"] else ""
        score_s = r["score"] if r["score"] is not None else "未就绪"
        bulls_s = r["bulls"] if r["bulls"] is not None else "—"
        bears_s = r["bears"] if r["bears"] is not None else "—"
        day_s = ("%+.2f%%" % r["day_pct"]) if r["day_pct"] is not None else "—"
        lines.append(
            "- %s %s%s：%s %s 分（%s多/%s空），收 %s（%s），覆盖率 %s%%"
            % (r["name"], r["code"], mark, "下午" if hybrid else "傍晚",
               score_s, bulls_s, bears_s, r["close"], day_s, r["coverage"])
        )
    lines.append("")
    lines.append("## 数据与额度")
    covs = [r["coverage"] for r in score_rows if r["coverage"] is not None]
    if covs:
        lines.append("- 覆盖率：最低 %s%%，最高 %s%%" % (min(covs), max(covs)))
    if mx_calls is not None:
        lines.append("- 妙想今日调用（面板统计）：%s 次" % mx_calls)
    else:
        lines.append("- 妙想今日调用：未取到")
    lines.append("- 流水账新增 %d 行，见 score_ledger.csv" % len(new_rows))
    if hybrid:
        timing = afternoon.get("timing") or {}
        scored = [s for s in afternoon.get("stocks", []) if s.get("scored_at")]
        by_cutoff = sum(1 for s in scored if s["scored_at"] <= "14:53:59")
        lines.append("- 下午流程：%s 开始，%s 结束；UZI 共用时 %s 秒，%d/%d 只在 14:53 前出分（可买）" % (
            timing.get("started"), timing.get("finished"),
            timing.get("uzi_seconds_total"), by_cutoff, len(scored)))
        if afternoon.get("status") not in (None, "ok"):
            lines.append("- ⚠️ 下午流程状态：%s（%s）" % (
                afternoon.get("status"), afternoon.get("error")))
    lines.append("")
    lines.append("## 修正清单（提案）")
    lines.append("- 提案的采纳/否决结果记入 DECISIONS.md（追加式决策台账，含决定者、理由、证据与复查日期）；未批的提案不改代码。")
    if hybrid:
        lines.append("- 混合版第一周：周五（2026-12-11）按胜率台账（真实交易 + 被跳过合格票的影子跟踪）判定 >65 阈值是否有效、混合版是否继续；在此之前不改规则。")
    review_path = os.path.join(OUT_DIR, "REVIEW_%s.md" % datestr)
    with open(review_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print("\n".join(lines))
    print("")
    print("# review file: %s" % review_path)
    print("# ledger: %s (+%d rows)" % (ledger_path, len(new_rows)))
    if WINRATE_INFO.get("summary"):
        print("# %s" % WINRATE_INFO["summary"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
