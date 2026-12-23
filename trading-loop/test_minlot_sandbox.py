import sys, os
sys.path.insert(0, os.path.expanduser("~/workspace/uzi-swing-top10"))
import test_hybrid_sandbox as t
from datetime import datetime
ah, hc = t.ah, t.hc

def stock(code, score, stop, target):
    return {"code": code, "name": code, "score": score, "coverage": 94,
            "is_st": False, "stop": stop, "target": target,
            "stop_source": "uzi_ma10", "target_source": "prior20h",
            "scored_at": datetime(2026,12,23,14,50,tzinfo=hc.CST)}

def run(stocks, quotes, positions=None):
    fake = t.FakeMX(positions=positions or [], quotes=quotes, enabled=False)
    clock = ah.SimClock(datetime(2026,12,23,14,53,tzinfo=hc.CST))
    deps = ah.Deps(clock=clock, mx=fake,
                   quotes_fn=lambda syms: {s.split(".")[0]: (quotes[s.split(".")[0]],)*3 for s in syms})
    buys, dec, _ = ah.buy_phase_mx(deps, "2026-12-23", False, "20261223", stocks, None)
    return buys, dec

ok = []
# 1 密尔克卫型: 67.5分 72.97元 1手7297>单只6000, 总预算够 -> 买100
b,d = run([stock("603713",67.5,70.77,76.63)], {"603713":72.97})
ok.append(("minlot100", b and b[0]["shares"]==100 and d["603713"]["sizing"]["min_lot_override"] is True))
# 2 STAR: 67分 40元 sizing=100<200 -> 补200股8000
b,d = run([stock("688001",67,38,44)], {"688001":40.0})
ok.append(("star200", b and b[0]["shares"]==200 and d["688001"]["sizing"]["min_lot_override"] is True))
# 3 1手超总预算: 250元*100=25000>20000 -> unaffordable
b,d = run([stock("603714",67,240,270)], {"603714":250.0})
ok.append(("over_total_skip", not b and d["603714"]["skip_reason"]=="unaffordable"))
# 4 已用15000, 剩余5000<7297 -> unaffordable
pos=[{"code":"300098","symbol":"300098.SZ","name":"旧仓","qty":100,"available":100,"cost_price":150.0,"cur_price":150.0}]
b,d = run([stock("603713",67.5,70.77,76.63)], {"603713":72.97}, positions=pos)
ok.append(("over_remaining_skip", not b and d["603713"]["skip_reason"]=="unaffordable"))
# 5 正常档位不受影响: 67分 10元 -> 600股, override False
b,d = run([stock("300001",67,9.5,11)], {"300001":10.0})
ok.append(("normal_tier", b and b[0]["shares"]==600 and d["300001"]["sizing"]["min_lot_override"] is False))

for n,v in ok: print(("PASS " if v else "FAIL ")+n)
print(f"{sum(v for _,v in ok)}/{len(ok)}")
sys.exit(0 if all(v for _,v in ok) else 1)
