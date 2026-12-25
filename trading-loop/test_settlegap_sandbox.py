#!/usr/bin/env python3
"""Sandbox: 台账失败留痕+缺口标记 (2026-12-26 Pi最小版)。
No orders, no network (next_bar stubbed)."""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import score60_ledger as s

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

tmp = tempfile.mkdtemp()
def stock(code, score):
    return {"code": code, "name": code, "score": score, "coverage": 94,
            "panel_price": 10.0, "stop": 9.0, "target": 11.0,
            "market": "SZ"}

# 12-24 三只: 一只正常结算, 一只取数失败(缺口); 12-25 一只待次日
json.dump({"date": "2026-12-24",
           "stocks": [stock("000001", 50.0), stock("000002", 44.6)],
           "buys": []},
          open(os.path.join(tmp, "afternoon_mx_20261224.json"), "w"))
json.dump({"date": "2026-12-25", "stocks": [stock("000003", 58.4)],
           "buys": []},
          open(os.path.join(tmp, "afternoon_mx_20261225.json"), "w"))

def stub(code, market, date):
    if code == "000001":
        return ({"date": "2026-12-25", "open": 10, "high": 10.5,
                 "low": 9.5, "close": 10.2}, "cache",
                {"sourcesTried": [{"source": "cache", "ok": True,
                                   "detail": "命中2026-12-25"}]})
    return (None, None,
            {"sourcesTried": [
                {"source": "cache", "ok": False,
                 "detail": "缓存无2026-12-24之后日线（缓存最新2026-12-24）"},
                {"source": "tencent", "ok": False,
                 "detail": "腾讯接口无返回/失败"}],
             "reason": "cache:无次日线；tencent:接口失败"})

s.HIDDEN = tmp
s.next_bar = stub
rows = s.collect()
by = {r["code"]: r for r in rows}
check("settled marked", by["000001"]["settleStatus"] == "settled")
check("old unsettled = gap_pending",
      by["000002"]["settleStatus"] == "gap_pending")
check("gap reason + sources kept",
      "tencent" in by["000002"]["settleGap"]["reason"]
      and len(by["000002"]["settleGap"]["sourcesTried"]) == 2
      and by["000002"]["settleGap"]["detectedAt"])
check("gap note visible", "未结算待补" in by["000002"]["note"])
check("latest day = awaiting_next_day (not gap)",
      by["000003"]["settleStatus"] == "awaiting_next_day"
      and by["000003"]["settleGap"] is None)

summ = s.summarize(rows)
p = summ["pendingSettlement"]
check("pending summary counts", p["gapCount"] == 1
      and p["awaitingNextDayCount"] == 1)
check("pending gap row detail", p["gapRows"][0]["code"] == "000002"
      and p["gapRows"][0]["reason"])
check("pending text", "1只未结算待补" in p["text"])

added1 = s.log_settle_failures(rows, hidden=tmp)
added2 = s.log_settle_failures(rows, hidden=tmp)
lines = open(os.path.join(tmp, "ledger_settle_failures.jsonl")).readlines()
check("failure log appended once, rerun idempotent",
      added1 == 1 and added2 == 0 and len(lines) == 1)
e = json.loads(lines[0])
check("failure log fields", e["code"] == "000002" and e["reason"]
      and e["detectedAt"] and e["sourcesTried"])

# 补结算幂等: 取数恢复后同一只结算, 不再是缺口, 日志不新增
s.next_bar = lambda c, m, d: ({"date": "2026-12-25", "open": 10,
                               "high": 11.5, "low": 9.5, "close": 10.5},
                              "cache", {"sourcesTried": []})
rows2 = s.collect()
by2 = {r["code"]: r for r in rows2}
check("backfill settles gap stock",
      by2["000002"]["settled"]
      and by2["000002"]["settleStatus"] == "settled")
check("no new failure log after backfill",
      s.log_settle_failures(rows2, hidden=tmp) == 0)

print("FAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
