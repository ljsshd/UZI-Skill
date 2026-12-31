"""Sandbox tests for screen_intraday gainers source fixes (2026-12-31).

Offline only: mocks requests.get or injects fetch functions. Run:

  python3 test_screen_source_sandbox.py

Prints PASS/FAIL per check and a final count; exit 1 on any failure.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
import types
from datetime import timedelta, timezone

# ---------------------------------------------------------------------------
# Minimal hybrid_common stub before importing screen_intraday
# ---------------------------------------------------------------------------

hc = types.ModuleType("hybrid_common")
hc.CST = timezone(timedelta(hours=8))
hc.UA = {"User-Agent": "sandbox-test"}
hc.market_of = lambda code6: (
    "SH" if str(code6).startswith(("60", "68"))
    else "SZ" if str(code6).startswith(("00", "30"))
    else "BJ")
hc._prefix = lambda code6: (
    "bj" + code6 if str(code6).startswith(("920", "4", "8"))
    else "sh" + code6 if str(code6).startswith(("6", "9"))
    else "sz" + code6)
hc.load_calendar = lambda: []
hc.is_trading_day = lambda today, days: True
hc.prev_trading_day = lambda today, days: "2026-12-30"
hc.load_daily = lambda code6: {}
hc.daily_closes = lambda code6, prev, prev2: (None, None)
hc.fetch_daily_rows = lambda code6, start, end: {}
hc.install_run_log = lambda *a, **k: None


def _save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


hc.save_json = _save_json
hc.load_json = _load_json
sys.modules["hybrid_common"] = hc

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)
try:
    import requests  # noqa: E402
except ImportError:  # offline/minimal python env: stub just enough for patching
    requests = types.ModuleType("requests")

    def _missing_get(*a, **k):
        raise RuntimeError("requests.get not patched in sandbox")

    requests.get = _missing_get
    sys.modules["requests"] = requests
import screen_intraday as si  # noqa: E402

CHECKS = []


def chk(name, cond, detail=""):
    CHECKS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


class FakeResp:
    def __init__(self, status=200, text="", data=None, json_error=False,
                 content=None, headers=None):
        self.status_code = status
        self.text = text
        self._data = data
        self._json_error = json_error
        self.content = content if content is not None else text.encode("utf-8")
        self.headers = headers if headers is not None else {
            "content-type": "application/json" if data is not None or not json_error
            else "text/html"}

    def json(self):
        if self._json_error:
            raise ValueError("No JSON object could be decoded")
        return self._data


def capture(fn):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            result = fn()
            err = None
        except Exception as e:  # noqa: BLE001
            result = None
            err = e
    return result, err, buf.getvalue()


def patch_requests_get(fake):
    orig = requests.get

    def wrapper(*args, **kwargs):
        return fake(*args, **kwargs)

    requests.get = wrapper
    return orig


def row_sina(code="600001", name="甲", trade=10.8, settle=10.0, pct=8.0):
    return {"code": code, "name": name, "trade": trade,
            "settlement": settle, "changepercent": pct}


def gainer(code="600001", name="甲", trade=10.8, settle=10.0, pct=8.0):
    return {"code": code, "name": name, "trade": trade, "settlement": settle,
            "changepercent": pct, "market": hc.market_of(code),
            "is_st": "ST" in name.upper()}


# ---------------------------------------------------------------------------
# 1. Sina non-JSON -> raise + structured log (http/body)
# ---------------------------------------------------------------------------

seen_kwargs = {}


def fake_nonjson(url, params=None, timeout=None, headers=None):
    seen_kwargs["timeout"] = timeout
    return FakeResp(status=200, text="<html>not json body here</html>",
                    data=None, json_error=True,
                    headers={"content-type": "text/html"})


orig_get = patch_requests_get(fake_nonjson)
try:
    res, err, log = capture(lambda: si.fetch_gainers_sina())
finally:
    requests.get = orig_get
chk("non-JSON raises ScreenSourceError",
    isinstance(err, si.ScreenSourceError) and err.source == "sina"
    and getattr(err, "attempts", None), f"err={err!r}")
chk("non-JSON log has http/body snippet",
    "http=200" in log and "body=" in log and "not json body" in log,
    log.strip()[:200])
chk("request timeout is 25s", seen_kwargs.get("timeout") == 25,
    str(seen_kwargs.get("timeout")))

# ---------------------------------------------------------------------------
# 2. HTTP 502 -> raise
# ---------------------------------------------------------------------------


def fake_502(url, params=None, timeout=None, headers=None):
    return FakeResp(status=502, text="bad gateway", data=None, json_error=True,
                    headers={"content-type": "text/html"})


orig_get = patch_requests_get(fake_502)
try:
    res, err, log = capture(lambda: si.fetch_gainers_sina())
finally:
    requests.get = orig_get
chk("HTTP 502 raises ScreenSourceError",
    isinstance(err, si.ScreenSourceError) and err.source == "sina"
    and "502" in err.detail, f"err={err!r}")
chk("HTTP 502 log has http=502 and body",
    "http=502" in log and "bad gateway" in log, log.strip()[:200])

# ---------------------------------------------------------------------------
# 3. Middle page failure -> raise, no partial return
# ---------------------------------------------------------------------------


def fake_midpage(url, params=None, timeout=None, headers=None):
    page = (params or {}).get("page", 1)
    if page == 1:
        return FakeResp(status=200, data=[
            row_sina("600001", "甲", 10.8, 10.0, 8.0),
        ])
    return FakeResp(status=502, text="middle page fail", data=None,
                    json_error=True)


orig_get = patch_requests_get(fake_midpage)
try:
    res, err, log = capture(lambda: si.fetch_gainers_sina())
finally:
    requests.get = orig_get
chk("middle page failure raises, no partial list",
    isinstance(err, si.ScreenSourceError) and err.source == "sina"
    and res is None and "page=2" in err.detail, f"res={res!r} err={err!r}")
chk("middle page failure log has page=2 + http=502",
    "page=2" in log and "http=502" in log, log.strip()[:200])

# ---------------------------------------------------------------------------
# 3b. hs_a succeeds + bj_a fails -> keep hs_a candidates, log SOURCE-WARN
# ---------------------------------------------------------------------------


def fake_bj_fail(url, params=None, timeout=None, headers=None):
    node = (params or {}).get("node")
    page = (params or {}).get("page", 1)
    if node == "hs_a":
        if page == 1:
            return FakeResp(status=200, data=[
                row_sina("600001", "甲", 10.8, 10.0, 8.0),
            ])
        return FakeResp(status=200, data=[])
    return FakeResp(status=502, text="bj node bad gateway", data=None,
                    json_error=True)


orig_get = patch_requests_get(fake_bj_fail)
try:
    res, err, log = capture(lambda: si.fetch_gainers_sina())
finally:
    requests.get = orig_get
chk("hs_a success + bj_a failure returns hs_a candidates without raising",
    err is None and res is not None and len(res) == 1
    and res[0]["code"] == "600001",
    f"err={err!r} res={res!r}")
chk("bj_a failure logged as SOURCE-WARN and skipped",
    "SOURCE-WARN" in log and "node=bj_a" in log and "http=502" in log,
    log.strip()[-240:])

# ---------------------------------------------------------------------------
# 4. Sina fails twice then succeeds; backoff sleeps 15/30
# ---------------------------------------------------------------------------

calls = {"n": 0}
sleeps = []


def fake_sina_flaky(br=None, stats=None):
    calls["n"] += 1
    if calls["n"] <= 2:
        raise si.ScreenSourceError("sina", f"flaky failure #{calls['n']}")
    if br is not None:
        br.append({**gainer("600099", "涨停", 11.0, 10.0, 10.02),
                   "reason": "gain_out_of_band", "detail": "pct 10.02"})
    if stats is not None:
        stats["raw_rows"] = 10
    return [gainer()]


orig_sina = si.fetch_gainers_sina
si.fetch_gainers_sina = fake_sina_flaky
try:
    outer = []
    meta = {}
    rows, err, log = capture(lambda: si.fetch_gainers(
        outer, sleep_fn=sleeps.append, max_sina_attempts=5, meta=meta))
finally:
    si.fetch_gainers_sina = orig_sina
chk("Sina fails twice then succeeds",
    err is None and len(rows) == 1 and meta.get("source") == "sina",
    f"err={err!r} rows={rows!r} src={meta.get('source')}")
chk("Sina backoff sleeps are 15 then 30",
    sleeps == [15, 30], str(sleeps))
chk("Sina retry success merges band rejects once",
    len(outer) == 1 and outer[0]["code"] == "600099", str(outer))
chk("source_attempts records 2 fails + 1 success",
    [a["ok"] for a in meta.get("attempts", [])] == [False, False, True],
    str(meta.get("attempts")))

# ---------------------------------------------------------------------------
# 5. Sina all fail -> Eastmoney succeeds, source=eastmoney
# ---------------------------------------------------------------------------

calls = {"n": 0}


def fake_sina_always_fail(br=None):
    calls["n"] += 1
    raise si.ScreenSourceError("sina", "sina down")


def fake_eastmoney_ok(br=None, stats=None):
    if stats is not None:
        stats["raw_rows"] = 3
    return [gainer("000001", "平安", 10.8, 10.0, 8.0)]


orig_sina = si.fetch_gainers_sina
orig_em = si.fetch_gainers_eastmoney
si.fetch_gainers_sina = fake_sina_always_fail
si.fetch_gainers_eastmoney = fake_eastmoney_ok
try:
    outer = []
    meta = {}
    sleeps = []
    rows, err, log = capture(lambda: si.fetch_gainers(
        outer, sleep_fn=sleeps.append, max_sina_attempts=3, meta=meta))
finally:
    si.fetch_gainers_sina = orig_sina
    si.fetch_gainers_eastmoney = orig_em
chk("Sina all fail -> Eastmoney success source=eastmoney",
    err is None and meta.get("source") == "eastmoney"
    and rows and rows[0]["code"] == "000001",
    f"err={err!r} src={meta.get('source')} rows={rows!r}")
chk("Sina 3 attempts -> sleeps 15,30",
    len(sleeps) == 2 and sleeps == [15, 30], str(sleeps))
chk("attempts summary includes eastmoney ok",
    any(a["source"] == "eastmoney" and a["ok"]
        for a in meta.get("attempts", [])))

# ---------------------------------------------------------------------------
# 6. All three sources fail -> aggregate ScreenSourceError
# ---------------------------------------------------------------------------


def fake_fail(name):
    def fn(br=None):
        raise si.ScreenSourceError(name, f"{name} exploded")
    return fn


orig = (si.fetch_gainers_sina, si.fetch_gainers_eastmoney,
        si.fetch_gainers_tencent)
si.fetch_gainers_sina = fake_fail("sina")
si.fetch_gainers_eastmoney = fake_fail("eastmoney")
si.fetch_gainers_tencent = fake_fail("tencent")
try:
    meta = {}
    outer = []
    rows, err, log = capture(lambda: si.fetch_gainers(
        outer, sleep_fn=lambda s: None, max_sina_attempts=2, meta=meta))
finally:
    (si.fetch_gainers_sina, si.fetch_gainers_eastmoney,
     si.fetch_gainers_tencent) = orig
chk("all sources fail -> ScreenSourceError aggregate",
    isinstance(err, si.ScreenSourceError) and err.source == "all"
    and all(x in err.detail for x in ("sina", "eastmoney", "tencent")),
    f"err={err!r}")
chk("aggregate error has attempts summary",
    len(err.attempts if isinstance(err, si.ScreenSourceError) else []) >= 4,
    str(getattr(err, "attempts", None)))

# ---------------------------------------------------------------------------
# 7. True no candidates (rows exist, none in band) -> empty, no failover
# ---------------------------------------------------------------------------

east_called = {"n": 0}


def fake_requests_no_candidates(url, params=None, timeout=None, headers=None):
    node = (params or {}).get("node")
    if node == "hs_a":
        return FakeResp(status=200, data=[
            row_sina("600001", "甲", 10.25, 10.0, 2.5),
        ])
    return FakeResp(status=200, data=[])


def fake_east_should_not_run(br=None):
    east_called["n"] += 1
    raise AssertionError("eastmoney must not be called for true empty band")


orig_get = patch_requests_get(fake_requests_no_candidates)
orig_em = si.fetch_gainers_eastmoney
si.fetch_gainers_eastmoney = fake_east_should_not_run
try:
    outer = []
    meta = {}
    rows, err, log = capture(lambda: si.fetch_gainers(
        outer, sleep_fn=lambda s: None, max_sina_attempts=2, meta=meta))
finally:
    requests.get = orig_get
    si.fetch_gainers_eastmoney = orig_em
chk("true no candidates returns [] without error/source switch",
    err is None and rows == [] and outer == []
    and meta.get("source") == "sina" and east_called["n"] == 0,
    f"err={err!r} rows={rows!r} src={meta.get('source')} em={east_called['n']}")

# ---------------------------------------------------------------------------
# 8. First page empty list -> suspicious failure, switch source
# ---------------------------------------------------------------------------


def fake_requests_empty_first(url, params=None, timeout=None, headers=None):
    return FakeResp(status=200, data=[])


def fake_east_after_empty(br=None):
    return [gainer("000002", "万科", 10.8, 10.0, 8.0)]


orig_get = patch_requests_get(fake_requests_empty_first)
orig_em = si.fetch_gainers_eastmoney
si.fetch_gainers_eastmoney = fake_east_after_empty
try:
    meta = {}
    sleeps = []
    rows, err, log = capture(lambda: si.fetch_gainers(
        [], sleep_fn=sleeps.append, max_sina_attempts=1, meta=meta))
finally:
    requests.get = orig_get
    si.fetch_gainers_eastmoney = orig_em
sina_empty_attempt = any(
    a.get("source") == "sina" and not a.get("ok")
    and "empty" in str(a.get("error", "")).lower()
    for a in meta.get("attempts", []))
chk("first page empty list treated suspicious and fails over",
    err is None and meta.get("source") == "eastmoney"
    and rows and rows[0]["code"] == "000002" and sina_empty_attempt,
    f"err={err!r} src={meta.get('source')} attempts={meta.get('attempts')}")

# ---------------------------------------------------------------------------
# 9. band_rejects not duplicated across retries
# ---------------------------------------------------------------------------

calls = {"n": 0}


def fake_sina_rejects_retry(br=None, stats=None):
    calls["n"] += 1
    if calls["n"] == 1:
        if br is not None:
            br.append({"code": "600901", "name": "失败尝试", "trade": 11.0,
                       "settlement": 10.0, "changepercent": 10.0,
                       "market": "SH", "is_st": False,
                       "reason": "gain_out_of_band", "detail": "attempt1"})
        raise si.ScreenSourceError("sina", "fail after partial reject")
    if br is not None:
        br.append({"code": "600902", "name": "成功尝试", "trade": 11.0,
                   "settlement": 10.0, "changepercent": 10.0,
                   "market": "SH", "is_st": False,
                   "reason": "gain_out_of_band", "detail": "attempt2"})
    if stats is not None:
        stats["raw_rows"] = 5
    return [gainer()]


orig_sina = si.fetch_gainers_sina
si.fetch_gainers_sina = fake_sina_rejects_retry
try:
    outer = []
    meta = {}
    sleeps = []
    rows, err, log = capture(lambda: si.fetch_gainers(
        outer, sleep_fn=sleeps.append, max_sina_attempts=3, meta=meta))
finally:
    si.fetch_gainers_sina = orig_sina
chk("failed attempt band_rejects discarded; success merged once",
    err is None and len(outer) == 1
    and outer[0]["code"] == "600902" and calls["n"] == 2,
    f"err={err!r} outer={outer!r}")

# ---------------------------------------------------------------------------
# 10. Backup fetcher parsing sanity (Eastmoney/Tencent, mocked HTTP)
# ---------------------------------------------------------------------------


def fake_eastmoney_resp(url, params=None, timeout=None, headers=None):
    return FakeResp(status=200, data={
        "data": {"diff": [
            {"f12": "000001", "f14": "平安银行", "f2": 10.8, "f3": 8.0,
             "f18": 10.0},
            {"f12": "000002", "f14": "万科A", "f2": 10.5, "f3": 5.0,
             "f18": 10.0},
            {"f12": "000003", "f14": "低于带宽", "f2": 10.1, "f3": 2.0,
             "f18": 9.9},
        ]}
    })


orig_get = patch_requests_get(fake_eastmoney_resp)
try:
    em_rows, em_err, _ = capture(lambda: si.fetch_gainers_eastmoney())
finally:
    requests.get = orig_get
chk("Eastmoney maps f12/f14/f2/f3/f18 and filters band",
    em_err is None and len(em_rows) == 2
    and em_rows[0]["code"] == "000001" and em_rows[0]["name"] == "平安银行"
    and em_rows[0]["trade"] == 10.8 and em_rows[0]["settlement"] == 10.0
    and em_rows[0]["changepercent"] == 8.0,
    f"err={em_err!r} rows={em_rows!r}")


def fake_tencent_missing_name(url, timeout=None, headers=None):
    text = ('v_sh600001="1~~600001~10.80~10.00~10.00~..."\n')
    return FakeResp(status=200, text=text, content=text.encode("utf-8"),
                    headers={"content-type": "text/plain"})


orig_get = patch_requests_get(fake_tencent_missing_name)
try:
    tc_rows, tc_err, _ = capture(
        lambda: si.fetch_gainers_tencent(pool=["600001"]))
finally:
    requests.get = orig_get
chk("Tencent missing name uses code placeholder and marks it",
    tc_err is None and len(tc_rows) == 1
    and tc_rows[0]["name"] == "600001"
    and tc_rows[0].get("name_missing") is True
    and tc_rows[0]["is_st"] is False,
    f"err={tc_err!r} rows={tc_rows!r}")


def fake_tencent_partial(url, timeout=None, headers=None):
    text = 'v_sh600001="1~甲~600001~10.80~10.00~10.00~..."\n'
    return FakeResp(status=200, text=text, content=text.encode("utf-8"))


orig_get = patch_requests_get(fake_tencent_partial)
try:
    tc_rows, tc_err, _ = capture(
        lambda: si.fetch_gainers_tencent(pool=[f"6000{i:02d}" for i in range(10)]))
finally:
    requests.get = orig_get
chk("Tencent coverage <90% raises incomplete ScreenSourceError",
    isinstance(tc_err, si.ScreenSourceError) and tc_err.source == "tencent"
    and "90%" in tc_err.detail, f"err={tc_err!r}")

# ---------------------------------------------------------------------------
# 11. Old injected gainers_fn path remains compatible; doc has source fields
# ---------------------------------------------------------------------------

orig_cal = hc.load_calendar
hc.load_calendar = lambda: ["2026-12-30", "2026-12-31"]
try:
    doc, doc_err, _ = capture(lambda: si.run_screen(
        "2026-12-31", gainers_fn=lambda band_rejects=None: [],
        minute_fn=lambda *a, **k: {}, close_fn=lambda *a: (10.0, 10.0),
        sleep_fn=lambda s: None))
finally:
    hc.load_calendar = orig_cal
chk("run_screen injected gainers_fn still works; doc records injected source",
    doc_err is None and doc is not None
    and doc.get("gainers_source") == "injected"
    and isinstance(doc.get("source_attempts"), list),
    f"err={doc_err!r} doc_keys={list(doc or {})}")

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

failed = [c for c in CHECKS if not c[1]]
print(f"\nTOTAL {len(CHECKS)} PASS {len(CHECKS) - len(failed)} FAIL {len(failed)}")
if failed:
    for name, _, detail in failed:
        print(f"  FAILED: {name} {detail}")
    sys.exit(1)
