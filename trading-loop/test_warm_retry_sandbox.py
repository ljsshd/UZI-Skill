#!/usr/bin/env python3
"""Sandbox: warm retry (fail,fail,ok / all fail / incomplete) + gap verify idempotent log. No network, no real cache writes."""
import json
import os
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["WARM_RETRY_INTERVAL_SEC"] = "0"
import warm_daily_cache as w  # noqa: E402

passed = failed = 0
def check(name, cond):
    global passed, failed
    print(("PASS" if cond else "FAIL"), name)
    passed, failed = passed + bool(cond), failed + (not cond)

tmp = tempfile.mkdtemp()
w.ATTEMPT_LOG = os.path.join(tmp, "attempts.jsonl")
w.RETRY_INTERVAL_SEC = 0
w.hc.is_trading_day = lambda d, days: True
w.hc.load_calendar = lambda: set()
w.merge_close = lambda c, d, o: "written"
now = datetime(2026, 12, 28, 15, 50, tzinfo=ZoneInfo("Asia/Shanghai"))

# fail, fail, ok
calls = {"n": 0}
def flaky():
    calls["n"] += 1
    if calls["n"] < 3:
        raise RuntimeError("sina http=403 json_parse_failed")
    return {f"{i:06d}": {"open":1,"high":1,"low":1,"close":1} for i in range(4001)}
w.sweep_sina_spot = flaky
check("retry then ok rc0", w.main(now) == 0 and calls["n"] == 3)
logs = [json.loads(l) for l in open(w.ATTEMPT_LOG)]
check("3 attempts logged", len(logs) == 3 and logs[0]["status"] == "error"
      and "403" in logs[0]["error"] and logs[2]["status"] == "ok"
      and logs[2]["swept"] == 4001 and all("startedAt" in l for l in logs))

# all fail -> rc1, exactly 3 attempts
os.remove(w.ATTEMPT_LOG); calls["n"] = 0
w.sweep_sina_spot = lambda: (_ for _ in ()).throw(ValueError("bad json"))
check("all fail rc1", w.main(now) == 1)
check("all fail 3 logs", len(open(w.ATTEMPT_LOG).readlines()) == 3)

# incomplete sweep retries then rc1
os.remove(w.ATTEMPT_LOG)
w.sweep_sina_spot = lambda: {"000001": {"open":1,"high":1,"low":1,"close":1}}
check("incomplete rc1", w.main(now) == 1)
logs = [json.loads(l) for l in open(w.ATTEMPT_LOG)]
check("incomplete logged", len(logs) == 3 and logs[0]["status"] == "incomplete")

# before 15:05 refused, no retry
check("refused rc2", w.main(datetime(2026,12,28,14,0,tzinfo=ZoneInfo("Asia/Shanghai"))) == 2)

print(f"{passed}/{passed+failed}")
raise SystemExit(1 if failed else 0)
