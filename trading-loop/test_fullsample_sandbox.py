#!/usr/bin/env python3
"""Sandbox: full-sample ledger (2026-12-25, sheet #6 step 1).
No orders, no network (next_bar stubbed)."""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import score60_ledger as s

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

# fee math (a): 100 shares, buy 10 -> exit 11 (+10% gross), cost 1000
net, bf, sf, notional = s.net_return_pct("000001", 10.0, 11.0)
check("notional 100 shares", notional == 1000.0)
check("fee buy min 5", bf == 5.0)
check("fee sell 5.55", sf == 5.55)
check("net a ~+8.94%", abs(net-8.945)<0.01)
# STAR 200 shares
_, _, _, notional_star = s.net_return_pct("688001", 10.0, 11.0)
check("STAR 200 shares", notional_star == 2000.0)
# fee math (b): fixed 6000 proportional, no minimum
check("net b +9.88%", s.net6000_return_pct(10.0, 11.0) == 9.88)
net0, _, _, _ = s.net_return_pct("000001", 10.0, 10.0)
check("flat net a -1.05% (min commission drag)", net0 == -1.05)
check("flat net b -0.11%", s.net6000_return_pct(10.0, 10.0) == -0.11)

tmp = tempfile.mkdtemp()
def stock(code, score, **kw):
    d = {"code": code, "name": code, "score": score, "coverage": 94,
         "panel_price": 10.0, "stop": 9.0, "target": 11.0, "market": "SZ"}
    d.update(kw)
    return d

stocks = [stock("000001", 70.0), stock("000002", 62.0),
          stock("000003", 50.0),
          stock("000004", None, panel_price=None, stop=None, target=None)]
json.dump({"date": "2026-12-22", "stocks": stocks, "buys": []},
          open(os.path.join(tmp, "afternoon_20261222.json"), "w"))
# duplicate same day in mx file must dedupe; override buy via exit record
json.dump({"date": "2026-12-22", "stocks": stocks, "buys": []},
          open(os.path.join(tmp, "afternoon_mx_20261222.json"), "w"))
json.dump({"date": "20261223", "exits": [
    {"status": "filled", "code6": "000001", "buy_date": "2026-12-22",
     "exit_qty": 100},
    {"status": "void", "code6": "000002", "buy_date": "2026-12-22",
     "exit_qty": 0}]},
    open(os.path.join(tmp, "exits_mx_20261223.json"), "w"))

s.HIDDEN = tmp
s.next_bar = lambda c, m, d: ({"date": "2026-12-23", "open": 10,
                               "high": 11.5, "low": 9.5, "close": 10.5},
                              "stub")
rows = s.collect()
check("dedupe both files, all 4 kept", len(rows) == 4)
by = {r["code"]: r for r in rows}
check("band >65", by["000001"]["band"] == ">65")
check("band 60-65", by["000002"]["band"] == "60-65")
check("band <60", by["000003"]["band"] == "<60")
check("unscored counted, unsettled, noted",
      by["000004"]["band"] == "unscored" and not by["000004"]["settled"]
      and "不能同口径" in by["000004"]["note"])
check("target exit gross +10 net a ~8.94 net b 9.88",
      by["000001"]["returnPct"] == 10.0
      and abs(by["000001"]["netReturnPct"] - 8.945) < 0.01
      and by["000001"]["net6000ReturnPct"] == 9.88)
check("override buy marked + shadowVoid",
      by["000001"]["realBuy"] and by["000001"]["overrideBuy"]
      and by["000001"]["shadowVoid"])
check("void exit not real buy", not by["000002"]["realBuy"])

summ = s.summarize(rows)
check("summary bands", summ["band65plus"]["settled"] == 1
      and summ["band6065"]["settled"] == 1
      and summ["bandUnder60"]["settled"] == 1
      and summ["all60"]["settled"] == 2
      and summ["allScored"]["settled"] == 3
      and summ["unscored"]["samples"] == 1)
check("excl real buys drops >65", summ["exclRealBuys"]["band65plus"]["settled"] == 0)
check("net avg present", abs(summ["allScored"]["avgNetReturnPct"] - 8.945) < 0.01)
check("composition 4=3+1", summ["composition"]["text"] == "4=3有分+1打分失败/未评分")
check("unscored reasons", summ["unscored"]["samples"] == 1)
check("correlation n=3", summ["correlation"]["n"] == 3)

print("FAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
