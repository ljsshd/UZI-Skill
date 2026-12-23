"""Shared MX （妙想） mockTrading API layer for the dual-account loop.

Endpoints (all POST, header `apikey` from ~/.uzi-skill/mx.env MX_APIKEY,
browser User-Agent -- the egress proxy 403s default UAs):
  /api/claw/mockTrading/balance | positions | orders | trade | cancel

Units: money fields are in 厘 (currencyUnit=1000 -> divide for yuan).
Prices are assumed yuan; a >10000 guard divides by 1000 (no A-share
trades above ~2000 yuan, so a five-figure "price" must be 厘).

Position/order field names were UNOBSERVED as of 2026-12-06 (account
empty, no orders yet). Normalizers try multiple candidate names and
keep the raw dict under "_raw" so the first real fills (Mon 2026-12-07
endpoint test, Tue 2026-12-08 buys) can be diagnosed from logs.

Observed live 2026-12-07 (endpoint test, order 263404800000036001):
  /trade resp data: {result:{status:0, interval:200}, uid, accID,
    secCode, secMkt, orderID, rc:0, rmsg:""} -- the order id field is
    `orderID` (capital ID); result.status is NOT an order status.
  /orders item: {id, type:5, status:2, dbStatus:1, time:<epoch s>,
    secCode, secMkt, drt:1, priceDec:2, price:911, count:100,
    tradeCount:0, tradePrice:0, secName} -- qty=`count`, filled=
    `tradeCount`, prices are integers scaled by 10^-priceDec
    (911 -> 9.11 yuan), side=`drt` (1=buy; sell unobserved, assumed 2),
    tradePrice 0 = no fill yet.
  /cancel working body: {"type":"order","orderId":...,"stockCode":...}
    (without type -> code 100 "操作类型错误"; without stockCode ->
    "股票代码不能为空"). Error shape: {success:false, status:100,
    code:100, message, data:null, requestId}.
Position field names remain unobserved (account still empty).

Order statuses (numeric): 2=reported(pending), 4=filled, 8=cancelled,
9=rejected. Pending = anything not in (4, 8, 9), including unparseable
statuses (conservative: blocks re-buys of the same code).

Test hooks (inert unless the env vars are set; production cron sets none):
  MX_FIXTURE: JSON file {"balance": resp, "positions": resp,
    "orders": resp, "trade": resp, "cancel": resp} of canned FULL API
    responses. mx_call returns them per endpoint and appends
    {"path", "body"} JSON lines to MX_FIXTURE_CALLS
    (default: <fixture path>.calls.jsonl).
  MX_QUOTES_FIXTURE: JSON {code6: [cur, open, prev_close]}.
  MX_OUT_DIR / MX_TOP10_DIR: directory overrides for sandbox runs.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

HOME = os.path.expanduser("~")
BASE = "https://mkapi2.dfcfs.com/finskillshub"
TOP10_DIR = os.environ.get("MX_TOP10_DIR", os.path.join(HOME, "workspace/uzi-swing-top10"))
OUT_DIR = os.environ.get(
    "MX_OUT_DIR",
    os.path.join(HOME, "workspace/goals/gametrader-simulated-a-share-trading/hidden_files"))
CST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
MX_CAP = 20000.0  # Taro's self-set cap on the 1,000,000 simulator account
MAX_HOLDINGS = 3
MIN_SCORE = 65
MIN_COVERAGE = 85.0
EXCLUDE_ST = True
MORNING_SELL_PCT = 1.03
STOP_PCT = 0.85
TARGET_PCT = 1.25

# Hybrid (2026-12-07): MX afternoon BUYS stay disabled until the endpoint
# re-test passes; the parent flips the flag file after a PASS report.
# Sell-side (monitor exits, close-exit sweep) is never gated by this flag.
MX_ENABLED = False
MX_ENABLED_FLAG = os.path.join(OUT_DIR, "mx_hybrid_enabled.json")


def mx_hybrid_enabled():
    """True only when the flag file says enabled (parent-controlled)."""
    try:
        with open(MX_ENABLED_FLAG, encoding="utf-8") as f:
            return bool(json.load(f).get("enabled"))
    except Exception:
        return MX_ENABLED

STATUS_REPORTED = 2
STATUS_FILLED = 4
STATUS_CANCELLED = 8
STATUS_REJECTED = 9
TERMINAL_STATUSES = {STATUS_FILLED, STATUS_CANCELLED, STATUS_REJECTED}


class MxError(RuntimeError):
    pass


def _load_fixture():
    path = os.environ.get("MX_FIXTURE")
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


FIXTURE = _load_fixture()


def mx_key():
    for line in open(os.path.join(HOME, ".uzi-skill/mx.env"), encoding="utf-8"):
        line = line.strip()
        if line.startswith("MX_APIKEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise MxError("no MX_APIKEY in ~/.uzi-skill/mx.env")


_LAST_CALL_TS = [0.0]
_MIN_INTERVAL = 0.4  # seconds between real API calls (balance hints interval=200ms)
_RATE_LIMIT_CODE = "112"  # 请求频率过高 -- observed 2026-12-06 after a call burst


def mx_call(path, body):
    """POST to the MX mockTrading API. Returns (http_status, resp_dict).
    Real calls are paced and retried with backoff on rate-limit (112)."""
    if FIXTURE is not None:
        name = path.rsplit("/", 1)[-1]
        calls_path = os.environ.get("MX_FIXTURE_CALLS") or (os.environ["MX_FIXTURE"] + ".calls.jsonl")
        with open(calls_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"path": path, "body": body}, ensure_ascii=False) + "\n")
        resp = FIXTURE.get(name)
        if resp is None:
            raise MxError("fixture has no canned response for %s" % name)
        return 200, resp
    key = mx_key()
    backoff = [2, 5, 10]
    attempt = 0
    while True:
        wait = _MIN_INTERVAL - (time.time() - _LAST_CALL_TS[0])
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(
            BASE + path,
            data=json.dumps(body).encode(),
            headers={"apikey": key, "Content-Type": "application/json", **UA},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                status, resp = r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                status, resp = e.code, json.loads(e.read().decode())
            except Exception:
                status, resp = e.code, {"raw": "unparseable"}
        _LAST_CALL_TS[0] = time.time()
        rate_limited = status == 429 or str(resp.get("code")) == _RATE_LIMIT_CODE
        if rate_limited and attempt < len(backoff):
            print("MX-RATE-LIMIT %s (attempt %d), retry in %ds"
                  % (path, attempt + 1, backoff[attempt]))
            time.sleep(backoff[attempt])
            attempt += 1
            continue
        return status, resp


def mx_data(path, body=None):
    """Call and unwrap `data`; raise MxError unless the API reports success."""
    status, resp = mx_call(path, body or {})
    code = resp.get("code")
    if status != 200 or str(code) not in ("200", "0"):
        raise MxError("%s failed: HTTP %s code=%s message=%s"
                      % (path, status, code, resp.get("message")))
    return resp.get("data") or {}


def pick(d, *names, default=None):
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return default


def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def money_yuan(v, unit=1000):
    n = _num(v)
    return n / unit if n is not None else None


def price_yuan(v):
    n = _num(v)
    if n is None:
        return None
    return n / 1000.0 if n > 10000 else n


def market_of(code6):
    if code6.startswith(("6", "9")):
        return "SH"
    if code6.startswith(("4", "8")):
        return "BJ"
    return "SZ"


def symbol_of(code6):
    return "%s.%s" % (code6, market_of(code6))


def code6_of(raw):
    s = str(raw or "").strip()
    return s.split(".")[0].zfill(6) if s else ""


def _scaled_price(o, *names):
    """Price from an MX dict, honoring the observed priceDec scaling
    (integer prices x 10^-priceDec, e.g. 911 with priceDec 2 -> 9.11).
    A raw 0 means 'no price yet' (tradePrice before any fill) -> None.
    Falls back to the >10000 heuristic when priceDec is absent."""
    raw = pick(o, *names)
    n = _num(raw)
    if n is None or n == 0:
        return None
    dec = _num(o.get("priceDec")) if isinstance(o, dict) else None
    if dec is not None:
        return round(n * (10 ** (-int(dec))), 4)
    return n / 1000.0 if n > 10000 else n


def _cost_price(p, cur_price):
    """Cost price from an MX position dict.

    Observed live 2026-12-11 (first real MX holding, Bailong Dongfang):
    costPrice arrives in li (7778 -> 7.778 yuan incl. fees) while the
    payload's priceDec=2 describes curPrice (781 -> 7.81). Applying
    priceDec to costPrice yielded 77.78 (10x), which corrupted the
    review's spent/P&L and would corrupt Monday's exit P&L. Parse with
    _scaled_price first, then sanity-anchor against cur_price: A-share
    daily limits (+-10%/20%) keep a 1-day holding's cost/cur ratio
    within roughly [0.8, 1.25], so a ratio outside [0.2, 5] means a
    scale error; shift by 10x only when that lands the ratio in
    [0.5, 2]. Returns (value, corrected_flag)."""
    base = _scaled_price(p, "costPrice", "avgCost", "buyPrice",
                         "cost", "openPrice", "avgPrice")
    if base is None or not cur_price:
        return base, False
    ratio = base / cur_price
    if 0.2 <= ratio <= 5:
        return base, False
    shifted = base / 10.0 if ratio > 5 else base * 10.0
    if 0.5 <= shifted / cur_price <= 2:
        return round(shifted, 4), True
    return base, False


def normalize_position(p):
    code6 = code6_of(pick(p, "stockCode", "code", "secCode", "symbol"))
    qty = _num(pick(p, "quantity", "posQty", "holdQty", "totalQty", "qty",
                    "volume", "holdQuantity", "count"), 0) or 0
    avail = _num(pick(p, "availQty", "availableQty", "canSellQty", "sellableQty",
                      "availQuantity", "enableQty", "availableQuantity", "canUseQty",
                      "availCount", "enableCount"))
    cur_price = _scaled_price(p, "curPrice", "lastPrice", "price",
                              "nowPrice", "marketPrice", "currentPrice")
    cost_price, cost_corrected = _cost_price(p, cur_price)
    return {
        "code": code6,
        "symbol": symbol_of(code6) if code6 else None,
        "name": pick(p, "stockName", "name", "secName"),
        "qty": int(qty),
        "available": int(avail) if avail is not None else None,
        "cost_price": cost_price,
        "cost_corrected": cost_corrected,
        "cur_price": cur_price,
        "profit": money_yuan(pick(p, "profit", "profitLoss", "floatProfit",
                                  "pnl", "profitAmount")),
        "mkt_value": money_yuan(pick(p, "mktValue", "marketValue", "posValue")),
        "_raw": p,
    }


def _norm_side(o):
    # Observed live 2026-12-07: side field is `drt` (1 = buy). The
    # `type` field in /orders items (e.g. 5) is NOT a side -- never
    # derive side from it.
    drt = o.get("drt")
    if drt is not None:
        s = str(drt).strip().lower()
        if s in ("1", "buy", "b", "买入", "买"):
            return "buy", drt
        if s in ("2", "sell", "s", "卖出", "卖"):
            return "sell", drt
    for field in ("side", "direction", "bsFlag", "tradeType", "entrustDirection"):
        v = o.get(field)
        if v is None:
            continue
        s = str(v).strip().lower()
        if s in ("buy", "b", "买入", "买") or "buy" in s:
            return "buy", v
        if s in ("sell", "s", "卖出", "卖") or "sell" in s:
            return "sell", v
        if s == "1":
            return "buy", v
        if s == "2":
            return "sell", v
    return None, pick(o, "drt", "side", "direction", "bsFlag")


def _norm_date(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        n = float(v)
        if n > 1e12:  # epoch ms
            return datetime.fromtimestamp(n / 1000, tz=CST).date().isoformat()
        if n > 1e9:  # epoch s
            return datetime.fromtimestamp(n, tz=CST).date().isoformat()
        s = str(int(n))
        if len(s) == 8:  # YYYYMMDD
            return "%s-%s-%s" % (s[:4], s[4:6], s[6:])
        return None
    s = str(v).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) >= 8 and s[:8].isdigit():
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    return None


def normalize_order(o):
    code6 = code6_of(pick(o, "stockCode", "code", "secCode", "symbol"))
    side, side_raw = _norm_side(o)
    status_raw = pick(o, "status", "orderStatus", "entrustStatus", "state")
    status = None
    try:
        status = int(status_raw)
    except (TypeError, ValueError):
        status = None
    filled_qty = _num(pick(o, "tradeCount", "dealQty", "filledQty", "tradeQty",
                           "dealQuantity", "filledQuantity", "dealVolume"))
    fill_price = _scaled_price(o, "tradePrice", "dealPrice", "avgDealPrice",
                               "fillPrice", "dealAvgPrice", "avgPrice")
    order_price = _scaled_price(o, "price", "orderPrice", "entrustPrice")
    if fill_price is None and status == STATUS_FILLED:
        fill_price = order_price
    return {
        "order_id": pick(o, "id", "orderID", "orderId", "entrustId", "orderNo",
                         "seqId", "entrustNo"),
        "code": code6,
        "symbol": symbol_of(code6) if code6 else None,
        "name": pick(o, "stockName", "name", "secName"),
        "side": side,
        "side_raw": side_raw,
        "status": status,
        "status_raw": status_raw,
        "qty": int(_num(pick(o, "count", "quantity", "orderQty", "entrustQty",
                             "qty", "volume"), 0) or 0),
        "filled_qty": int(filled_qty) if filled_qty is not None else None,
        "price": order_price,
        "fill_price": fill_price,
        "date": _norm_date(pick(o, "createTime", "orderTime", "entrustTime",
                                "date", "time", "dealTime")),
        "pending": status not in TERMINAL_STATUSES,
        "_raw": o,
    }


def mx_balance():
    d = mx_data("/api/claw/mockTrading/balance")
    unit = _num(d.get("currencyUnit"), 1000) or 1000
    return {
        "avail_yuan": money_yuan(d.get("availBalance"), unit),
        "total_yuan": money_yuan(d.get("totalAssets"), unit),
        "pos_value_yuan": money_yuan(d.get("totalPosValue"), unit),
        "frozen_yuan": money_yuan(d.get("frozenMoney"), unit),
        "init_yuan": money_yuan(d.get("initMoney"), unit),
        "calc_time": d.get("calcTime"),
        "acc_name": d.get("accName"),
        "raw": d,
    }


def mx_positions():
    d = mx_data("/api/claw/mockTrading/positions")
    unit = _num(d.get("currencyUnit"), 1000) or 1000
    rows = d.get("posList") or d.get("positions") or []
    return {
        "positions": [normalize_position(p) for p in rows],
        "avail_yuan": money_yuan(d.get("availBalance"), unit),
        "total_yuan": money_yuan(d.get("totalAssets"), unit),
        "pos_value_yuan": money_yuan(d.get("totalPosValue"), unit),
        "total_profit_yuan": money_yuan(d.get("totalProfit"), unit),
        "raw": d,
    }


def mx_orders():
    d = mx_data("/api/claw/mockTrading/orders")
    rows = d.get("orders") or d.get("orderList") or []
    return [normalize_order(o) for o in rows]


def mx_trade(side, code6, price, qty, market):
    """Place an order. Returns (ok, order_id, status, raw_resp).

    status is the ORDER status when the response carries one; the real
    /trade response carries only data.result.status=0 (not an order
    status), so status is usually None here -- poll /orders for it.
    When the API accepts but no order id can be parsed (the 2026-12-07
    bug: field is `orderID`), recover by loose-matching /orders on
    code+side+qty (+price for limit orders); exactly one candidate is
    required. ok=True with order_id=None is returned only when the
    order was accepted AND recovered; accepted-but-unrecoverable
    returns ok=False with note in resp["_parse_error"] so callers fail
    loudly instead of losing track of a live order."""
    body = {"type": side, "stockCode": code6, "price": price,
            "quantity": int(qty), "useMarketPrice": bool(market)}
    status, resp = mx_call("/api/claw/mockTrading/trade", body)
    code = resp.get("code")
    ok = status == 200 and str(code) in ("200", "0")
    data = resp.get("data") or {}
    order_id = pick(data, "orderID", "orderId", "id", "entrustId",
                    "orderNo", "seqId", "entrustNo")
    if order_id is None and isinstance(data.get("order"), dict):
        order_id = pick(data["order"], "orderID", "orderId", "id",
                        "entrustId", "orderNo")
    if order_id is None and isinstance(data.get("result"), dict):
        order_id = pick(data["result"], "orderID", "orderId", "id",
                        "entrustId", "orderNo")
    st_raw = pick(data, "orderStatus")
    try:
        st = int(st_raw)
    except (TypeError, ValueError):
        st = None
    if ok and order_id is None:
        recovered = _recover_order_id(side, code6, price, qty, market)
        if recovered is not None:
            order_id = recovered
            resp["_recovered_order_id"] = True
        else:
            resp["_parse_error"] = "accepted but order id unparsed/unrecovered"
            return False, None, st, resp
    return ok, order_id, st, resp


def _recover_order_id(side, code6, price, qty, market):
    """Loose-match a just-placed order in /orders. Conservative: only a
    unique match on code+side+qty (+price within a tick for limit
    orders) with a non-terminal status is accepted."""
    try:
        orders = mx_orders()
    except Exception:
        return None
    cands = []
    for o in orders:
        if o["code"] != code6 or o["side"] != side:
            continue
        if o["qty"] != int(qty):
            continue
        if o["status"] in TERMINAL_STATUSES and o["status"] != STATUS_FILLED:
            continue
        if not market and price is not None and o["price"] is not None:
            if abs(o["price"] - price) > 0.011:
                continue
        cands.append(o)
    if len(cands) == 1:
        return cands[0]["order_id"]
    return None


def mx_cancel(order_id, code6=None):
    """Cancel one order. Working body (verified live 2026-12-07):
    {"type":"order","orderId":...,"stockCode":...}. Returns
    (ok, body_used, raw_resp)."""
    candidates = []
    if code6:
        candidates.append({"type": "order", "orderId": str(order_id),
                           "stockCode": code6})
    candidates.append({"type": "order", "orderId": str(order_id)})
    candidates.append({"orderId": order_id})
    if code6:
        candidates.append({"orderId": order_id, "stockCode": code6})
    candidates.append({"id": order_id})
    candidates.append({"entrustId": order_id})
    last = None
    for body in candidates:
        status, resp = mx_call("/api/claw/mockTrading/cancel", body)
        last = resp
        if status == 200 and str(resp.get("code")) in ("200", "0"):
            return True, body, resp
    return False, None, last


def tencent_quotes(symbols):
    """Batch Tencent quotes. Returns {code6: (current, open, prev_close)}.
    Field 3 = current price, field 5 = today's open, field 4 = prev close.
    (Copied from buy_open.py; MX_QUOTES_FIXTURE overrides for tests.)"""
    fx_path = os.environ.get("MX_QUOTES_FIXTURE")
    if fx_path:
        with open(fx_path, encoding="utf-8") as f:
            fx = json.load(f)
        return {k: tuple(v) for k, v in fx.items()}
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
        print("TENCENT-WARN quote fetch failed: %s" % e)
    return out


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_calendar():
    cal = load_json(os.path.join(TOP10_DIR, "backtest_cache/calendar.json"), {}) or {}
    return cal.get("days", []) or []


def is_trading_day(today, days):
    """Calendar-primary trading-day check (MX balance carries no session
    date; calcTime is only a sanity signal). Falls back to Mon-Fri when
    the calendar is missing or today is beyond its range."""
    if days and today <= days[-1]:
        return today in days
    return date.fromisoformat(today).weekday() < 5


def prev_trading_day(today, days):
    if today in days:
        i = days.index(today)
        if i >= 1:
            return days[i - 1]
    d = date.fromisoformat(today) - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


STATE_PATH = os.path.join(OUT_DIR, "mx_positions_state.json")


def load_state():
    return load_json(STATE_PATH, {"buys": [], "sells": []}) or {"buys": [], "sells": []}


def save_state(state):
    os.makedirs(OUT_DIR, exist_ok=True)
    save_json(STATE_PATH, state)


def refresh_state_from_orders(state, orders):
    """Update recorded buys/sells with fill price/status from /orders."""
    by_id = {str(o["order_id"]): o for o in orders if o.get("order_id") is not None}
    for rec in state.get("buys", []) + state.get("sells", []):
        o = by_id.get(str(rec.get("order_id")))
        if o:
            rec["status"] = o.get("status")
            if o.get("fill_price") is not None:
                rec["fill_price"] = o["fill_price"]
            if o.get("filled_qty") is not None:
                rec["filled_qty"] = o["filled_qty"]


def buy_info_for(code6, orders, state):
    """(buy_date, fill_price) for a held code: latest filled buy from
    /orders first, then our own state ledger."""
    best = None
    for o in orders:
        if o["code"] == code6 and o["side"] == "buy" and o["status"] == STATUS_FILLED:
            if best is None or (o.get("date") or "") >= (best.get("date") or ""):
                best = o
    if best is not None:
        return best.get("date"), best.get("fill_price")
    recs = [r for r in state.get("buys", []) if r.get("code") == code6]
    if recs:
        r = recs[-1]
        return r.get("date"), r.get("fill_price") or r.get("est_price")
    return None, None


def spent_yuan(positions):
    """Money committed to open positions (cost basis). Falls back to
    market value per position when cost is unobserved. Returns
    (spent, basis_note)."""
    total = 0.0
    basis = "cost"
    for p in positions:
        if p.get("cost_price") is not None:
            total += p["qty"] * p["cost_price"]
        elif p.get("mkt_value") is not None:
            total += p["mkt_value"]
            basis = "mixed(mkt fallback)"
        elif p.get("cur_price") is not None:
            total += p["qty"] * p["cur_price"]
            basis = "mixed(cur fallback)"
        else:
            basis = "partial(unknown position value)"
    return round(total, 2), basis


def fees_est(cost):
    return max(0.0003 * cost, 5.0)


# ---------------------------------------------------------------------------
# Sell confirmation + void-order retry (2026-12-14, Taro approved)
#
# Incident: 2026-12-14 14:56:24 market sell (Bailong Dongfang 700sh,
# order 263474700000053815) ended status 9 (rejected/void), filled 0,
# discovered only after close. Sell paths previously submitted and
# assumed. sell_confirmed() polls /orders until filled / void /
# timeout, resubmits ONLY after the previous order is confirmed void
# (status 9, filled 0) or cancelled (8), at most MAX_SELL_RETRIES
# resubmits, and never resubmits at/after 14:56:30 (14:57 close
# auction: cancel/replace rules change). A pending order older than
# ~30s is cancelled and, only after the cancel is confirmed, the
# remainder is resubmitted; an unconfirmed cancel stops the flow
# (no blind resubmit -> no double sell). Unrecoverable void reasons
# (insufficient sellable qty, outside trading hours, halted) stop
# retrying immediately. Every step is appended to result["events"]
# and passed to log_fn for durable traces.
# ---------------------------------------------------------------------------

SELL_RETRY_DEADLINE = (14, 56, 30)  # no resubmit at/after this CST time
SELL_POLL_INTERVAL = 3.0            # seconds between /orders polls
SELL_PENDING_TIMEOUT = 30.0         # pending longer -> cancel + resubmit
SELL_CONFIRM_TIMEOUT = 120.0        # max wait per submitted order
MAX_SELL_RETRIES = 2                # resubmits after the first order

_UNRECOVERABLE_HINTS = (
    "持仓不足", "可用不足", "可卖不足", "可用数量", "可卖数量", "持仓数量",
    "非交易", "不在交易", "交易时间外", "已收盘", "收盘后", "停牌",
    "T+1", "t+1", "当日买入", "不可卖", "无法卖出",
    "资金不足", "可用资金", "余额不足", "不可买", "无法买入",
)


def _void_reason(order):
    """Best-effort rejection reason from a normalized order's raw dict."""
    raw = (order or {}).get("_raw") or {}
    for k in ("rmsg", "message", "reason", "remark", "errorMsg",
              "errorMessage", "rejectReason", "statusDesc", "desc"):
        v = raw.get(k)
        if v:
            return str(v)
    return None


def _unrecoverable(reason):
    return bool(reason) and any(h in reason for h in _UNRECOVERABLE_HINTS)


def _in_retry_window(now):
    """Resubmits allowed only inside a trading session and strictly
    before 14:56:30 (morning session retries are fine)."""
    t = (now.hour, now.minute, now.second)
    if (9, 30, 0) <= t <= (11, 30, 0):
        return True
    return (13, 0, 0) <= t < SELL_RETRY_DEADLINE


def _trade_confirmed(side, mx, code6, price, qty, *, now_fn=None, sleep_fn=None,
                   log_fn=None, poll_interval=SELL_POLL_INTERVAL,
                   pending_timeout=SELL_PENDING_TIMEOUT,
                   confirm_timeout=SELL_CONFIRM_TIMEOUT,
                   max_retries=MAX_SELL_RETRIES):
    """Market buy/sell `qty` shares with fill confirmation + void retry.

    `mx` is any namespace with mx_trade/mx_orders (mx_cancel optional)
    and STATUS_* constants -- the real module or a sandbox fake.
    Returns a dict: outcome in {filled, rejected_unrecoverable,
    retries_exhausted, pending_unconfirmed, unconfirmed_timeout,
    submit_failed}, order_ids, attempts, filled_qty, fill_price,
    last_status, void_reason, must_sell_tomorrow, events[]."""
    now_fn = now_fn or (lambda: datetime.now(CST))
    sleep_fn = sleep_fn or time.sleep
    label = "BUY-CONFIRM" if side == "buy" else "SELL-CONFIRM"
    events = []

    def log(msg):
        events.append(msg)
        print(msg)
        if log_fn:
            log_fn(msg)

    remaining = int(qty)
    filled_total = 0
    fill_value = 0.0
    order_ids = []
    attempts = 0
    last_status = None
    void_reason = None
    outcome = None

    while remaining > 0:
        if attempts > 0:
            # A resubmit is a retry: bounded count + session/deadline.
            if attempts > max_retries:
                outcome = "retries_exhausted"
                break
            if not _in_retry_window(now_fn()):
                outcome = "retries_exhausted"
                log("%s %s: retry blocked, outside retry window "
                    "(now %s, deadline 14:56:30)" % (label, code6, now_fn().strftime("%H:%M:%S")))
                break
        attempts += 1
        try:
            ok, order_id, _st, resp = mx.mx_trade(
                side, code6, price, remaining, market=True)
        except Exception as e:  # noqa: BLE001
            log("%s %s: attempt %d submit call failed: %s"
                % (label, code6, attempts, e))
            outcome = "submit_failed"
            break
        if not ok or order_id is None:
            msg = (resp or {}).get("message") or (resp or {}).get("code")
            log("%s %s: attempt %d submit rejected: %s"
                % (label, code6, attempts, msg))
            void_reason = str(msg) if msg else None
            if _unrecoverable(void_reason):
                outcome = "rejected_unrecoverable"
                break
            # No order exists, so a resubmit cannot double-sell.
            continue
        order_ids.append(order_id)
        log("%s %s: attempt %d submitted %s %d sh, order %s"
            % (label, code6, attempts, side, remaining, order_id))

        submitted_at = now_fn()
        cancel_sent_at = None
        order_done = False
        while not order_done:
            sleep_fn(poll_interval)
            try:
                cur = next((o for o in mx.mx_orders()
                            if str(o.get("order_id")) == str(order_id)), None)
            except Exception as e:  # noqa: BLE001
                log("%s %s: orders poll failed: %s" % (label, code6, e))
                cur = None
            elapsed = (now_fn() - submitted_at).total_seconds()
            if cur is not None:
                last_status = cur.get("status")
                fq = cur.get("filled_qty") or 0
                fp = cur.get("fill_price")
                if last_status == mx.STATUS_FILLED:
                    filled_total += fq
                    if fp:
                        fill_value += fp * fq
                    remaining -= fq
                    log("%s %s: order %s FILLED %d sh @ %s "
                        "(remaining %d)" % (label, code6, order_id, fq, fp, remaining))
                    order_done = True
                    break
                if last_status in (mx.STATUS_REJECTED, mx.STATUS_CANCELLED):
                    # Confirmed void: only now may we resubmit. Any
                    # partial fill on a void order is credited first.
                    if fq:
                        filled_total += fq
                        if fp:
                            fill_value += fp * fq
                        remaining -= fq
                    void_reason = _void_reason(cur)
                    log("%s %s: order %s VOID status %s filled %d "
                        "reason=%s" % (label, code6, order_id, last_status, fq,
                                       void_reason or "unknown"))
                    if _unrecoverable(void_reason):
                        outcome = "rejected_unrecoverable"
                    order_done = True
                    break
            # Still pending (status 2 / unknown / not yet visible).
            if cancel_sent_at is not None:
                if (now_fn() - cancel_sent_at).total_seconds() > pending_timeout:
                    log("%s %s: ALARM cancel of order %s "
                        "unconfirmed after %.0fs; NOT resubmitting "
                        "(double-trade risk)" % (label, code6, order_id, pending_timeout))
                    outcome = "pending_unconfirmed"
                    order_done = True
                continue
            if elapsed > pending_timeout and _in_retry_window(now_fn()):
                cancel_fn = getattr(mx, "mx_cancel", None)
                if cancel_fn is None:
                    log("%s %s: ALARM order %s pending %.0fs and "
                        "no cancel API; NOT resubmitting"
                        % (label, code6, order_id, elapsed))
                    outcome = "pending_unconfirmed"
                    order_done = True
                    break
                try:
                    cok, _body, cresp = cancel_fn(order_id, code6)
                except Exception as e:  # noqa: BLE001
                    cok, cresp = False, {"message": str(e)}
                log("%s %s: order %s pending %.0fs, cancel %s (%s)"
                    % (label, code6, order_id, elapsed,
                       "accepted" if cok else "FAILED",
                       (cresp or {}).get("message", "")))
                if not cok:
                    outcome = "pending_unconfirmed"
                    order_done = True
                    break
                cancel_sent_at = now_fn()
                continue
            if elapsed > confirm_timeout:
                log("%s %s: ALARM order %s unconfirmed after "
                    "%.0fs (last status %s)" % (label, code6, order_id, elapsed,
                                                last_status))
                outcome = "unconfirmed_timeout"
                order_done = True
                break
        if outcome is not None:
            break
        # else: filled (remaining may be >0 on partial) or void ->
        # loop resubmits the remainder within retry bounds.

    if outcome is None:
        outcome = "filled" if remaining <= 0 else "retries_exhausted"
    now = now_fn()
    must_sell = side == "sell" and remaining > 0 and (
        (now.hour, now.minute) >= (15, 0) or not _in_retry_window(now)
        or outcome in ("rejected_unrecoverable", "pending_unconfirmed",
                       "unconfirmed_timeout", "submit_failed"))
    return {
        "outcome": outcome,
        "order_ids": order_ids,
        "order_id": order_ids[-1] if order_ids else None,
        "attempts": attempts,
        "filled_qty": filled_total,
        "fill_price": round(fill_value / filled_total, 4) if filled_total else None,
        "remaining_qty": max(remaining, 0),
        "last_status": last_status,
        "void_reason": void_reason,
        "must_sell_tomorrow": bool(must_sell),
        "pending_buy": bool(side == "buy" and remaining > 0),
        "events": events,
    }


def sell_confirmed(mx, code6, price, qty, **kw):
    return _trade_confirmed("sell", mx, code6, price, qty, **kw)


def buy_confirmed(mx, code6, price, qty, **kw):
    """Buy twin of sell_confirmed (2026-12-21, Taro approved 1+3+4):
    3s poll, resubmit only after confirmed void/cancel (<=2 retries,
    none at/after 14:56:30), pending >30s -> cancel and resubmit
    only after cancel confirmed (status 8), still market orders.
    Unfilled remainder -> pending_buy=True for next-open watch."""
    return _trade_confirmed("buy", mx, code6, price, qty, **kw)
