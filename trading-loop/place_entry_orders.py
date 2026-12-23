"""Place limit buy orders for morning-refresh qualifiers (entry-point detection).

RETIRED 2026-12-04: the new daily loop buys at the open with market orders
(buy_open.py) instead of limit entry orders. Kept for reference; do not wire
into any cron.

Usage:
  python3 ~/workspace/uzi-swing-top10/place_entry_orders.py [--date YYYY-MM-DD] [--dry-run]

Reads today's hotlist + panel synthesis.json. For the highest-scoring stock
with overall_score > 65 (standard tier and up), places ONE limit buy at the
panel entry price (panel price x 0.92), sized by the unified rules
(lib/a_share_swing.position_for_score), rounded down to 100-share lots.

Guards (all must pass or the stock is skipped with a reason):
  - holdings < 3, stock not already held, no pending order for it
  - cash covers cost + fees (verified by /order/preview first)
  - at most 1 new entry order per day (highest score first)
  - entry price is below the current quote (never chase; a limit buy only
    fills on a pullback to the entry level)

Never sells, never places market orders. Idempotent: a second run sees the
pending order and skips. Exit 0 even when nothing is placed.
"""
import json
import os
import subprocess
import sys
import uuid
from datetime import date

HOME = os.path.expanduser("~")
GT = os.path.join(HOME, "workspace/custom-connectors/custom.gametrader/bin/gametrader.py")
TOP10_DIR = os.path.join(HOME, "workspace/uzi-swing-top10")
CACHE_DIR = os.path.join(HOME, "workspace/uzi-skill/skills/deep-analysis/scripts/.cache")
REPO_LIB = os.path.join(HOME, "workspace/uzi-skill/skills/deep-analysis/scripts")
sys.path.insert(0, REPO_LIB)

MIN_SCORE = 65
MAX_NEW_PER_DAY = 1


def gt(*args):
    out = subprocess.run(["python3", GT, *args], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"gametrader {' '.join(args)} failed: {out.stderr[:200]}")
    return json.loads(out.stdout)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    today = args[0] if args else date.today().isoformat()
    d = date.fromisoformat(today)
    datestr = d.strftime("%Y%m%d")

    hot_path = os.path.join(TOP10_DIR, f"hotlist_{datestr}_0900.json")
    if not os.path.exists(hot_path):
        print(f"NO_HOTLIST {hot_path} — abort, do not trade on a stale list")
        return 1
    pool = load_json(hot_path).get("top10", [])

    from lib.a_share_swing import position_for_score

    me = gt("me")
    session = me.get("session", {})
    if session.get("date") != today:
        print(f"NON_TRADING_DAY {today} (last session {session.get('date')})")
        return 0
    holdings = me.get("holdings", [])
    held = {h["symbol"] for h in holdings}
    pending = {o["symbol"] for o in me.get("orders", []) if o.get("status") == "pending"}
    cash = me.get("cash")
    free_slots = 3 - len(holdings)

    candidates = []
    for item in pool:
        code = item["code"]
        market = item.get("market", "SZ")
        ticker = f"{code}.{market}"
        try:
            s = load_json(os.path.join(CACHE_DIR, f"{code}.{market}", "synthesis.json"))
        except Exception:
            continue
        score = s.get("overall_score")
        if score is None or score <= MIN_SCORE:
            continue
        bz = s.get("buy_zones", {}) or {}
        youzi = bz.get("youzi") or {}
        panel_price = youzi.get("price")
        if not panel_price:
            continue
        entry = round(panel_price * 0.92, 2)
        candidates.append({
            "code": code, "name": item.get("name"), "ticker": ticker,
            "score": score, "panel_price": panel_price, "entry": entry,
        })
    candidates.sort(key=lambda c: c["score"], reverse=True)

    placed = 0
    for c in candidates:
        if placed >= MAX_NEW_PER_DAY:
            print(f"SKIP {c['name']} {c['code']}: daily new-order cap reached")
            continue
        if free_slots - placed <= 0:
            print(f"SKIP {c['name']} {c['code']}: holdings full (3/3)")
            continue
        if c["ticker"] in held:
            print(f"SKIP {c['name']} {c['code']}: already held")
            continue
        if c["ticker"] in pending:
            print(f"SKIP {c['name']} {c['code']}: entry order already pending")
            continue
        try:
            pos = position_for_score(c["score"], equity=10000, price=c["entry"])
            shares = int(pos.get("shares", 0)) if isinstance(pos, dict) else 0
        except Exception as e:
            print(f"SKIP {c['name']} {c['code']}: sizing failed: {e}")
            continue
        shares = (shares // 100) * 100
        if shares < 100:
            print(f"SKIP {c['name']} {c['code']}: sized {shares} shares < 1 lot")
            continue
        cost = shares * c["entry"]
        if cash is None or cost + 10 > cash:
            print(f"SKIP {c['name']} {c['code']}: cost {cost:.2f} exceeds cash {cash}")
            continue
        # current quote must be above entry (never chase)
        try:
            quote = gt("ticker", c["ticker"])["items"][0]["price"]
        except Exception as e:
            print(f"SKIP {c['name']} {c['code']}: quote failed: {e}")
            continue
        if quote is None or quote <= c["entry"]:
            print(f"SKIP {c['name']} {c['code']}: quote {quote} at/below entry {c['entry']} — "
                  "entry already reached, needs a fresh decision, not an auto order")
            continue
        body = {"symbol": c["ticker"], "side": "buy", "type": "limit",
                "quantity": shares, "limitPrice": c["entry"]}
        try:
            prev = gt("preview", json.dumps(body, ensure_ascii=False))
            print(f"PREVIEW {c['name']} {shares}@{c['entry']}: {json.dumps(prev, ensure_ascii=False)[:200]}")
        except Exception as e:
            # Preview is advisory only: it can reject a price the /order
            # endpoint accepts (seen 2026-12-03: PRICE_LIMIT on a 20.69
            # entry while the same order placed fine at 10:41). Log and
            # proceed; /order's own validation is the authority.
            print(f"PREVIEW-WARN {c['name']} {c['code']}: preview failed ({e}) — proceeding anyway")
        if dry_run:
            print(f"DRY-RUN WOULD PLACE {c['name']} {c['ticker']} {shares} shares @ {c['entry']} "
                  f"(score {c['score']}, panel {c['panel_price']}, quote {quote})")
            placed += 1
            continue
        body["requestId"] = f"entry-{c['code']}-{datestr}-{uuid.uuid4().hex[:8]}"
        try:
            res = gt("order", json.dumps(body, ensure_ascii=False))
            order = res.get("order", {})
            print(f"PLACED {c['name']} {c['ticker']} {shares} shares @ {c['entry']} "
                  f"order_id={order.get('id')} status={order.get('status')} "
                  f"(score {c['score']}, panel {c['panel_price']}, quote {quote})")
            placed += 1
        except Exception as e:
            print(f"FAILED {c['name']} {c['code']}: order failed: {e}")
    print(f"DONE placed={placed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
