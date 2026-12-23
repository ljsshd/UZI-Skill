#!/usr/bin/env python3
"""Analyze Day-1 excursions of the 62 overnight-backtest trades and
simulate stop/target exit combos for the hybrid (buy afternoon Day 0,
exit Day 1) design. Screen-only trades (no UZI filter) -- reference
floor, not a prediction for the UZI-filtered hybrid."""
import json
import statistics as st
from pathlib import Path

BASE = Path("/home/hatch/workspace/uzi-swing-top10")
DAILY = BASE / "backtest_cache/daily"

doc = json.load(open(BASE / "backtest_cache/trades.json"))
trades = doc["trades"]

rows = []
missing = 0
for t in trades:
    d = json.load(open(DAILY / f"{t['code']}.json"))
    by = {r["date"]: r for r in d["rows"]}
    r = by.get(t["sell_date"])
    if r is None:
        missing += 1
        continue
    bp = t["buy_price"]
    rows.append({
        "code": t["code"], "date": t["date"], "buy": bp,
        "open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"],
        "shares": t["shares"],
    })
print(f"trades with Day-1 OHLC: {len(rows)} (missing {missing})")


def pct(xs, q):
    xs = sorted(xs)
    i = min(len(xs) - 1, max(0, int(q * len(xs))))
    return xs[i]


for name in ("open", "high", "low", "close"):
    rets = [r[name] / r["buy"] - 1 for r in rows]
    print(f"Day1 {name:5s} ret vs buy: p10 {pct(rets,.1)*100:+.1f}%  p25 {pct(rets,.25)*100:+.1f}%  "
          f"med {pct(rets,.5)*100:+.1f}%  p75 {pct(rets,.75)*100:+.1f}%  p90 {pct(rets,.9)*100:+.1f}%  "
          f"mean {st.mean(rets)*100:+.2f}%")

for th in (0.03, 0.05, 0.08, 0.10):
    n = sum(1 for r in rows if r["high"] / r["buy"] - 1 >= th)
    print(f"  high >= +{th*100:.0f}%: {n}/{len(rows)} ({n/len(rows)*100:.0f}%)")
for th in (-0.03, -0.05, -0.08):
    n = sum(1 for r in rows if r["low"] / r["buy"] - 1 <= th)
    print(f"  low  <= {th*100:.0f}%: {n}/{len(rows)} ({n/len(rows)*100:.0f}%)")
gap_dn = sum(1 for r in rows if r["open"] / r["buy"] - 1 <= -0.05)
print(f"  open gaps down >=5%: {gap_dn}/{len(rows)}")


def net_of(r, exit_price):
    amt = r["shares"] * exit_price
    sell_fee = max(5.0, 0.0003 * amt) + 0.0005 * amt
    return amt - sell_fee - 2000.0 - 5.0


def sim(stop, target, morning_tp=None):
    """stop/target as signed returns (e.g. -0.05, +0.05). Exit Day 1.
    Gap through a level fills at the open; both-hit assumes stop first."""
    nets = []
    kinds = {}
    for r in rows:
        bp = r["buy"]
        sl, tl = bp * (1 + stop), bp * (1 + target)
        if morning_tp is not None and r["open"] >= bp * (1 + morning_tp):
            ep, kind = r["open"], "morning_tp"
        elif r["open"] <= sl:
            ep, kind = r["open"], "gap_stop"
        elif r["open"] >= tl:
            ep, kind = r["open"], "gap_target"
        elif r["low"] <= sl and r["high"] >= tl:
            ep, kind = sl, "stop_first"
        elif r["low"] <= sl:
            ep, kind = sl, "stop"
        elif r["high"] >= tl:
            ep, kind = tl, "target"
        else:
            ep, kind = r["close"], "close"
        nets.append(net_of(r, ep))
        kinds[kind] = kinds.get(kind, 0) + 1
    wins = sum(1 for n in nets if n > 0)
    return wins, st.mean(nets), sum(nets), kinds


print("\n--- exit-rule simulations (62 screen-only trades, ¥2,000 each) ---")
base = [net_of(r, r["open"]) for r in rows]
print(f"open-exit baseline: win {sum(1 for n in base if n>0)}/{len(base)} "
      f"({sum(1 for n in base if n>0)/len(base)*100:.1f}%), avg {st.mean(base):+.2f}, total {sum(base):+.2f}")
for stop, target in [(-0.03, 0.03), (-0.03, 0.05), (-0.05, 0.05), (-0.05, 0.08),
                     (-0.08, 0.08), (-0.05, 0.03), (-0.15, 0.25)]:
    w, avg, tot, kinds = sim(stop, target)
    print(f"stop {stop*100:+.0f}% / target {target*100:+.0f}%: win {w}/{len(rows)} "
          f"({w/len(rows)*100:.1f}%), avg {avg:+.2f}, total {tot:+.2f}, exits {kinds}")
w, avg, tot, kinds = sim(-0.05, 0.05, morning_tp=0.03)
print(f"morning-TP +3% then stop -5%/target +5%: win {w}/{len(rows)} "
      f"({w/len(rows)*100:.1f}%), avg {avg:+.2f}, total {tot:+.2f}, exits {kinds}")
w, avg, tot, kinds = sim(-0.03, 0.05, morning_tp=0.03)
print(f"morning-TP +3% then stop -3%/target +5%: win {w}/{len(rows)} "
      f"({w/len(rows)*100:.1f}%), avg {avg:+.2f}, total {tot:+.2f}, exits {kinds}")
