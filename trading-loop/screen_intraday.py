"""Intraday 14:31 screen for the hybrid loop (2026-12-07).

Same Douyin-rule funnel as screen_live.py (identical stage semantics,
funnel schema, and MA5 definition), but run live at ~14:31 on
intraday prices instead of after the close:
  A) gainers band: current gain in [+3%, +9.9%] (Sina changepercent
     AND trade/settlement gain both in band).
  B) first-day-up: current price > yesterday close (Sina `settlement`
     = yesterday close) AND yesterday close <= day-before close
     (daily cache + akshare fetch fallback that refreshes the cache).
  C) 10-min check at the 14:30 bar: MA5(14:30 bar) > MA5(previous
     bar) AND close_1430 > MA5 AND gain1430 in [3%, 9.9%]. The 14:30
     bar is awaited (retry until ~14:34) since the screen starts at
     14:31.
Rank by gain1430 desc, top 10 -> screen_YYYYMMDD.json (same schema
as screen_live.py). Target completion <= 14:40.

Usage: uzi-venv/bin/python screen_intraday.py [--date YYYY-MM-DD]
Run log: hidden_files/logs/screen_YYYYMMDD.log
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402

CACHE = os.path.join(BASE, "backtest_cache")
MINUTE_DIR = os.path.join(CACHE, "minute_live")
CST = hc.CST
UA = hc.UA

BJ_COVERAGE_NOTE = ("BJ (Beijing) excluded at screen by explicit filter "
                    "(Taro 2026-12-07: high account threshold; BJ data "
                    "sparse in UZI sources, simulator trading support "
                    "unverified)")
RULE = "first-day-up + gain 3-9.9% + 10-min MA5 up at 14:30 + 14:30 gain 3-9.9%"

REQUEST_TIMEOUT_S = 25
SINA_MAX_PAGES = 25
EASTMONEY_MAX_PAGES = 50
GAINERS_DEADLINE_S = 480.0
SINA_RETRY_DELAYS = (15, 30, 60, 60, 60, 60, 60, 60, 60)


class ScreenSourceError(RuntimeError):
    """A gainers source failed (never swallowed as an empty candidate list)."""

    def __init__(self, source, detail="", attempts=None):
        self.source = source
        self.detail = detail
        self.attempts = list(attempts) if attempts is not None else []
        super().__init__(f"{source}: {detail}")


def _body_snippet(text, limit=200):
    if text is None:
        return ""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", errors="replace")
    return " ".join(str(text).split())[:limit]


def _resp_text(resp, encoding=None):
    if resp is None:
        return ""
    content = None
    try:
        content = getattr(resp, "content", None)
    except Exception:  # noqa: BLE001
        content = None
    if isinstance(content, (bytes, bytearray)) and content:
        raw = bytes(content)
        if encoding:
            try:
                return raw.decode(encoding)
            except Exception:  # noqa: BLE001
                pass
        try:
            return raw.decode("utf-8")
        except Exception:  # noqa: BLE001
            try:
                return raw.decode("gbk")
            except Exception:  # noqa: BLE001
                return raw.decode("utf-8", errors="replace")
    try:
        return resp.text or ""
    except Exception:  # noqa: BLE001
        return ""


def _log_req_fail(source, node, page, resp=None, body=None, error=None):
    status = getattr(resp, "status_code", None) if resp is not None else None
    headers = getattr(resp, "headers", None) if resp is not None else None
    ctype = ""
    if headers is not None:
        try:
            ctype = headers.get("content-type") or headers.get("Content-Type") or ""
        except Exception:  # noqa: BLE001
            ctype = ""
    if body is None:
        body = _resp_text(resp)
    if isinstance(body, (bytes, bytearray)):
        blen = len(body)
    else:
        blen = len(body or "")
        try:
            if resp is not None and getattr(resp, "content", None) is not None:
                blen = len(getattr(resp, "content"))
        except Exception:  # noqa: BLE001
            pass
    err_name = type(error).__name__ if error is not None else "SourceError"
    err_msg = _body_snippet(str(error), 120) if error is not None else ""
    print(f"SOURCE-REQ-FAIL source={source} node={node} page={page} "
          f"http={status if status is not None else 'none'} "
          f"content_type={ctype or 'none'} len={blen} "
          f"body=\"{_body_snippet(body, 200)}\" "
          f"error_class={err_name} error={err_msg}")


def _log_source_warn(source, node, page, resp=None, body=None, error=None,
                     detail=""):
    status = getattr(resp, "status_code", None) if resp is not None else None
    headers = getattr(resp, "headers", None) if resp is not None else None
    ctype = ""
    if headers is not None:
        try:
            ctype = headers.get("content-type") or headers.get("Content-Type") or ""
        except Exception:  # noqa: BLE001
            ctype = ""
    if body is None:
        body = _resp_text(resp)
    if isinstance(body, (bytes, bytearray)):
        blen = len(body)
    else:
        blen = len(body or "")
        try:
            if resp is not None and getattr(resp, "content") is not None:
                blen = len(getattr(resp, "content"))
        except Exception:  # noqa: BLE001
            pass
    err_name = type(error).__name__ if error is not None else "SourceError"
    err_msg = _body_snippet(str(error), 120) if error is not None else ""
    print(f"SOURCE-WARN source={source} node={node} page={page} "
          f"http={status if status is not None else 'none'} "
          f"content_type={ctype or 'none'} len={blen} "
          f"body=\"{_body_snippet(body, 200)}\" "
          f"error_class={err_name} error={err_msg} "
          f"detail={_body_snippet(detail, 200)}; skipped")


def _log_source_ok(source, pages, candidates, rejects, elapsed_s, extra=""):
    print(f"SOURCE-OK source={source} pages={pages} "
          f"candidates={candidates} band_rejects={rejects} "
          f"elapsed={elapsed_s:.2f}s" + (f" {extra}" if extra else ""))


def _prefix(code6: str) -> str:
    return hc._prefix(code6)


def _is_bj(code6: str) -> bool:
    """Beijing Stock Exchange codes: 920xxx (new) and 43/83/87/88xxxx."""
    return code6.startswith(("920", "83", "87", "88", "43"))


# ---------------------------------------------------------------------------
# Live fetchers (injectable for sandbox tests)
# ---------------------------------------------------------------------------

def fetch_gainers_sina(band_rejects=None, stats=None):
    """All SH/SZ gainers with current gain in [+3%, +9.9%] (intraday).
    Any page/request failure raises ScreenSourceError after logging a
    structured line; partial results are never returned on error.
    band rejects are merged into band_rejects only on full success."""
    import requests

    t0 = time.monotonic()
    out = []
    rejects = []
    seen = set()
    pages = 0
    raw_rows = 0
    nodes = ("hs_a", "bj_a")
    for node in nodes:
        page = 1
        while page <= SINA_MAX_PAGES:
            params = {"page": page, "num": 100, "sort": "changepercent", "asc": 0,
                      "node": node, "symbol": "", "_solt": 2}
            try:
                r = requests.get(
                    "https://vip.stock.finance.sina.com.cn/quotes_service/api/"
                    "json_v2.php/Market_Center.getHQNodeData",
                    params=params, timeout=REQUEST_TIMEOUT_S, headers=UA)
            except Exception as e:  # noqa: BLE001
                detail = (f"request failed node={node} page={page}: "
                          f"{type(e).__name__}: {str(e)[:160]}")
                if node == "bj_a":
                    _log_source_warn("sina", node, page, None, error=e,
                                     detail=detail)
                    break
                _log_req_fail("sina", node, page, None, error=e)
                raise ScreenSourceError(
                    "sina", detail,
                    attempts=[{"source": "sina", "node": node, "page": page,
                               "ok": False, "error": detail}]) from e
            status = getattr(r, "status_code", 200)
            body_text = _resp_text(r)
            if status != 200:
                detail = f"HTTP {status} node={node} page={page}"
                if node == "bj_a":
                    _log_source_warn(
                        "sina", node, page, r, body=body_text,
                        error=ScreenSourceError("sina", f"HTTP {status}"),
                        detail=detail)
                    break
                _log_req_fail("sina", node, page, r, body=body_text,
                              error=ScreenSourceError("sina", f"HTTP {status}"))
                raise ScreenSourceError(
                    "sina", detail,
                    attempts=[{"source": "sina", "node": node, "page": page,
                               "http": status, "ok": False, "error": detail}])
            try:
                rows = r.json()
            except Exception as e:  # noqa: BLE001
                detail = (f"non-JSON response node={node} page={page}: "
                          f"{type(e).__name__}: {str(e)[:120]}")
                if node == "bj_a":
                    _log_source_warn("sina", node, page, r, body=body_text,
                                     error=e, detail=detail)
                    break
                _log_req_fail("sina", node, page, r, body=body_text, error=e)
                raise ScreenSourceError(
                    "sina", detail,
                    attempts=[{"source": "sina", "node": node, "page": page,
                               "ok": False, "error": detail}]) from e
            if not isinstance(rows, list):
                err = TypeError(f"expected list, got {type(rows).__name__}")
                detail = (f"non-list JSON node={node} page={page}: "
                          f"got {type(rows).__name__}")
                if node == "bj_a":
                    _log_source_warn("sina", node, page, r, body=body_text,
                                     error=err, detail=detail)
                    break
                _log_req_fail("sina", node, page, r, body=body_text, error=err)
                raise ScreenSourceError(
                    "sina", detail,
                    attempts=[{"source": "sina", "node": node, "page": page,
                               "ok": False, "error": detail}]) from err
            if not rows:
                break
            pages += 1
            raw_rows += len(rows)
            last_pct = None
            for row in rows:
                try:
                    pct = float(row["changepercent"])
                    last_pct = pct
                    code = str(row["code"]).zfill(6)
                    if code in seen:
                        continue
                    trade = float(row["trade"])
                    settle = float(row["settlement"])
                except (KeyError, ValueError, TypeError):
                    continue
                seen.add(code)
                gain = trade / settle - 1 if settle else None
                name = row.get("name") or code
                g = {"code": code, "name": name, "trade": trade,
                     "settlement": settle, "changepercent": pct,
                     "market": hc.market_of(code),
                     "is_st": "ST" in str(name).upper()}
                if 3.0 <= pct <= 9.9 and gain is not None and 0.03 <= gain <= 0.099:
                    out.append(g)
                elif pct >= 3.0:
                    rejects.append({**g, "reason": "gain_out_of_band",
                                    "detail": f"pct {pct:.2f}, trade/settlement "
                                              f"gain {None if gain is None else round(gain * 100, 2)}"})
            if last_pct is not None and last_pct < 3.0:
                break
            page += 1
            time.sleep(0.3)
    if band_rejects is not None:
        band_rejects.extend(rejects)
    if stats is not None:
        stats.update({"pages": pages, "raw_rows": raw_rows,
                      "candidates": len(out), "band_rejects": len(rejects)})
    _log_source_ok("sina", pages, len(out), len(rejects),
                   time.monotonic() - t0, f"raw_rows={raw_rows}")
    return out


def fetch_gainers_eastmoney(band_rejects=None, stats=None):
    """Backup source: Eastmoney push2 A-share list sorted by f3 desc,
    pz=100, stop when page's last pct < 3. Any failure raises
    ScreenSourceError; partial results are never returned."""
    import requests

    t0 = time.monotonic()
    out = []
    rejects = []
    seen = set()
    pages = 0
    raw_rows = 0
    page = 1
    while page <= EASTMONEY_MAX_PAGES:
        params = {
            "pn": page, "pz": 100, "po": 1, "np": 1,
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": 2, "invt": 2, "fid": "f3",
            "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
            "fields": "f12,f14,f2,f3,f18",
        }
        try:
            r = requests.get("https://push2.eastmoney.com/api/qt/clist/get",
                             params=params, timeout=REQUEST_TIMEOUT_S, headers=UA)
        except Exception as e:  # noqa: BLE001
            _log_req_fail("eastmoney", "hs_a", page, None, error=e)
            detail = (f"request failed page={page}: "
                      f"{type(e).__name__}: {str(e)[:160]}")
            raise ScreenSourceError(
                "eastmoney", detail,
                attempts=[{"source": "eastmoney", "page": page, "ok": False,
                           "error": detail}]) from e
        status = getattr(r, "status_code", 200)
        body_text = _resp_text(r)
        if status != 200:
            _log_req_fail("eastmoney", "hs_a", page, r, body=body_text,
                          error=ScreenSourceError("eastmoney", f"HTTP {status}"))
            detail = f"HTTP {status} page={page}"
            raise ScreenSourceError(
                "eastmoney", detail,
                attempts=[{"source": "eastmoney", "page": page, "http": status,
                           "ok": False, "error": detail}])
        try:
            doc = r.json()
        except Exception as e:  # noqa: BLE001
            _log_req_fail("eastmoney", "hs_a", page, r, body=body_text, error=e)
            detail = (f"non-JSON response page={page}: "
                      f"{type(e).__name__}: {str(e)[:120]}")
            raise ScreenSourceError(
                "eastmoney", detail,
                attempts=[{"source": "eastmoney", "page": page, "ok": False,
                           "error": detail}]) from e
        if not isinstance(doc, dict):
            err = TypeError(f"expected object, got {type(doc).__name__}")
            _log_req_fail("eastmoney", "hs_a", page, r, body=body_text, error=err)
            detail = f"bad JSON schema page={page}: got {type(doc).__name__}"
            raise ScreenSourceError(
                "eastmoney", detail,
                attempts=[{"source": "eastmoney", "page": page, "ok": False,
                           "error": detail}]) from err
        data = doc.get("data") or {}
        diff = data.get("diff") if isinstance(data, dict) else None
        if diff is None:
            diff = []
        if not isinstance(diff, list):
            err = TypeError(f"expected list diff, got {type(diff).__name__}")
            _log_req_fail("eastmoney", "hs_a", page, r, body=body_text, error=err)
            detail = f"bad diff type page={page}: got {type(diff).__name__}"
            raise ScreenSourceError(
                "eastmoney", detail,
                attempts=[{"source": "eastmoney", "page": page, "ok": False,
                           "error": detail}]) from err
        if not diff:
            break
        pages += 1
        raw_rows += len(diff)
        last_pct = None
        for row in diff:
            try:
                code = str(row["f12"]).zfill(6)
                pct = float(row["f3"])
                last_pct = pct
                if code in seen:
                    continue
                trade = float(row["f2"])
                settle = float(row["f18"])
            except (KeyError, ValueError, TypeError):
                continue
            seen.add(code)
            gain = trade / settle - 1 if settle else None
            name = row.get("f14") or code
            g = {"code": code, "name": name, "trade": trade,
                 "settlement": settle, "changepercent": pct,
                 "market": hc.market_of(code),
                 "is_st": "ST" in str(name).upper()}
            if 3.0 <= pct <= 9.9 and gain is not None and 0.03 <= gain <= 0.099:
                out.append(g)
            elif pct >= 3.0:
                rejects.append({**g, "reason": "gain_out_of_band",
                                "detail": f"pct {pct:.2f}, trade/settlement "
                                          f"gain {None if gain is None else round(gain * 100, 2)}"})
        if last_pct is not None and last_pct < 3.0:
            break
        page += 1
    if band_rejects is not None:
        band_rejects.extend(rejects)
    if stats is not None:
        stats.update({"pages": pages, "raw_rows": raw_rows,
                      "candidates": len(out), "band_rejects": len(rejects)})
    _log_source_ok("eastmoney", pages, len(out), len(rejects),
                   time.monotonic() - t0, f"raw_rows={raw_rows}")
    return out


def fetch_gainers_tencent(band_rejects=None, stats=None, pool=None):
    """Backup source: local daily-cache stock pool queried at
    qt.gtimg.cn in batches of 200. Parses price/prev-close/name and
    computes pct. Coverage < 90% raises ScreenSourceError (incomplete).
    Missing names use the code as placeholder and are flagged."""
    import requests

    t0 = time.monotonic()
    if pool is None:
        daily_dir = os.path.join(CACHE, "daily")
        try:
            pool = sorted(f[:-5] for f in os.listdir(daily_dir)
                          if f.endswith(".json"))
        except OSError as e:
            detail = f"daily pool unavailable ({daily_dir}): {e}"
            _log_req_fail("tencent", "pool", 0, None, error=e)
            raise ScreenSourceError(
                "tencent", detail,
                attempts=[{"source": "tencent", "ok": False,
                           "error": detail}]) from e
    pool = [str(c).zfill(6) for c in dict.fromkeys(pool)]
    if not pool:
        detail = "empty local stock pool"
        _log_req_fail("tencent", "pool", 0, None, error=ValueError(detail))
        raise ScreenSourceError(
            "tencent", detail,
            attempts=[{"source": "tencent", "ok": False, "error": detail}])

    out = []
    rejects = []
    seen = set()
    covered = set()
    batch_size = 200
    batches = 0
    batch_failures = []
    for start in range(0, len(pool), batch_size):
        batch = pool[start:start + batch_size]
        batches += 1
        page_no = batches
        symbols = [_prefix(code) for code in batch]
        url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
        try:
            r = requests.get(url, timeout=REQUEST_TIMEOUT_S, headers=UA)
        except Exception as e:  # noqa: BLE001
            _log_req_fail("tencent", "pool", page_no, None, error=e)
            batch_failures.append(f"batch {page_no} request failed: "
                                  f"{type(e).__name__}: {str(e)[:120]}")
            continue
        status = getattr(r, "status_code", 200)
        text = _resp_text(r)
        if status != 200:
            _log_req_fail("tencent", "pool", page_no, r, body=text,
                          error=ScreenSourceError("tencent", f"HTTP {status}"))
            batch_failures.append(f"batch {page_no} HTTP {status}")
            continue
        for m in re.finditer(r'v_([A-Za-z0-9_]+)="([^"]*)"', text):
            key, payload = m.group(1), m.group(2)
            fields = payload.split("~")
            if len(fields) < 5:
                continue
            code_from_key = key[-6:]
            raw_code = fields[2] if len(fields) > 2 else ""
            code = (str(raw_code).zfill(6)
                    if str(raw_code).isdigit() and len(str(raw_code)) <= 6
                    else code_from_key)
            try:
                trade = float(fields[3])
                settle = float(fields[4])
            except (ValueError, TypeError):
                continue
            if trade <= 0 or settle <= 0:
                continue
            covered.add(code)
            if code in seen:
                continue
            seen.add(code)
            pct = (trade / settle - 1) * 100
            raw_name = fields[1] if len(fields) > 1 else ""
            name_missing = not (raw_name or "").strip()
            name = code if name_missing else raw_name
            gain = trade / settle - 1
            g = {"code": code, "name": name, "trade": trade,
                 "settlement": settle, "changepercent": pct,
                 "market": hc.market_of(code),
                 "is_st": "ST" in str(name).upper(),
                 "name_missing": name_missing}
            if 3.0 <= pct <= 9.9 and 0.03 <= gain <= 0.099:
                out.append(g)
            elif pct >= 3.0:
                rejects.append({**g, "reason": "gain_out_of_band",
                                "detail": f"pct {pct:.2f}, trade/settlement "
                                          f"gain {round(gain * 100, 2)}"})
    coverage = len(covered) / len(pool) if pool else 0.0
    if coverage < 0.9:
        details = [f"coverage {len(covered)}/{len(pool)} = "
                   f"{coverage * 100:.1f}% < 90% (incomplete)"]
        details.extend(batch_failures[:3])
        detail = "; ".join(details)
        _log_req_fail("tencent", "pool", batches, None, error=ValueError(detail))
        raise ScreenSourceError(
            "tencent", detail,
            attempts=[{"source": "tencent", "ok": False, "coverage": coverage,
                       "error": detail}])
    if band_rejects is not None:
        band_rejects.extend(rejects)
    if stats is not None:
        stats.update({"pages": batches, "raw_rows": len(covered),
                      "candidates": len(out), "band_rejects": len(rejects),
                      "coverage": coverage})
    _log_source_ok("tencent", batches, len(out), len(rejects),
                   time.monotonic() - t0,
                   f"raw_rows={len(covered)} coverage={coverage * 100:.1f}%")
    return out


def _source_accepts_stats(fn):
    import inspect
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if "stats" in sig.parameters:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD
               for p in sig.parameters.values())


def _invoke_source(fn, temp_rejects, stats):
    if _source_accepts_stats(fn):
        return fn(temp_rejects, stats=stats)
    return fn(temp_rejects)


def fetch_gainers(band_rejects=None, sleep_fn=None, deadline_s=GAINERS_DEADLINE_S,
                  clock=None, max_sina_attempts=10, meta=None):
    """Gainers orchestration with structured retry/failover.

    Primary Sina: retries with backoff 15/30/60/60...s inside an
    ~8-minute monotonic budget. Then Eastmoney push2, then Tencent
    batch quote. All failures raise ScreenSourceError with the per-source
    summary; an empty first page is treated as suspicious failure, while
    rows that simply yield no in-band candidates are a valid empty result.
    Band rejects are accumulated in a temporary list per attempt and
    only merged on success (no duplicates across retries).
    """
    if sleep_fn is None:
        sleep_fn = time.sleep
    if clock is None:
        clock = time.monotonic
    attempts = []
    if meta is not None:
        meta["attempts"] = attempts
        meta["source"] = None
    started = clock()
    last_errors = {}

    def record_error(source, source_err, extra=None):
        rec = {"source": source, "ok": False,
               "error": getattr(source_err, "detail", str(source_err))}
        if extra:
            rec.update(extra)
        attempts.append(rec)
        detail = rec["error"]
        last_errors[source] = detail
        print(f"SOURCE-ATTEMPT-FAIL source={source} error={_body_snippet(detail, 240)}")

    # --- Primary: Sina with backoff retries ---
    sina_count = max(1, int(max_sina_attempts))
    for attempt_no in range(1, sina_count + 1):
        t_att = clock()
        temp_rejects = []
        stats = {}
        try:
            rows = _invoke_source(fetch_gainers_sina, temp_rejects, stats)
        except Exception as e:  # noqa: BLE001
            record_error("sina", e, {"attempt": attempt_no})
        else:
            raw_rows = stats.get("raw_rows",
                                 len(rows) + len(temp_rejects))
            if raw_rows == 0:
                err = ScreenSourceError(
                    "sina",
                    "suspicious empty result: first page returned 0 raw rows")
                record_error("sina", err, {"attempt": attempt_no})
            else:
                if band_rejects is not None:
                    band_rejects.extend(temp_rejects)
                attempts.append({"source": "sina", "attempt": attempt_no,
                                 "ok": True, "rows": raw_rows,
                                 "candidates": len(rows),
                                 "band_rejects": len(temp_rejects),
                                 "duration_s": round(clock() - t_att, 2)})
                if meta is not None:
                    meta["source"] = "sina"
                print(f"SOURCE-SELECTED source=sina attempt={attempt_no} "
                      f"candidates={len(rows)} raw_rows={raw_rows}")
                return rows
        if attempt_no >= sina_count:
            break
        delay = (SINA_RETRY_DELAYS[attempt_no - 1]
                 if attempt_no - 1 < len(SINA_RETRY_DELAYS) else 60)
        if clock() - started + delay > deadline_s:
            print(f"SOURCE-BUDGET-EXHAUSTED source=sina "
                  f"elapsed={clock() - started:.0f}s delay={delay}s "
                  f"deadline={deadline_s:.0f}s")
            attempts.append({"source": "sina", "ok": False,
                             "error": f"deadline budget exhausted before retry "
                                      f"(delay {delay}s)"})
            last_errors.setdefault(
                "sina", f"deadline budget exhausted (delay {delay}s)")
            break
        print(f"SOURCE-RETRY source=sina attempt={attempt_no} "
              f"next_delay={delay}s")
        sleep_fn(delay)

    # --- Backup 1: Eastmoney push2 ---
    for source, fn in (("eastmoney", fetch_gainers_eastmoney),
                       ("tencent", fetch_gainers_tencent)):
        t_att = clock()
        temp_rejects = []
        stats = {}
        try:
            rows = _invoke_source(fn, temp_rejects, stats)
        except Exception as e:  # noqa: BLE001
            record_error(source, e, {"attempt": 1})
            continue
        raw_rows = stats.get("raw_rows", len(rows) + len(temp_rejects))
        if raw_rows == 0:
            err = ScreenSourceError(
                source,
                "suspicious empty result: first page returned 0 raw rows")
            record_error(source, err, {"attempt": 1})
            continue
        if band_rejects is not None:
            band_rejects.extend(temp_rejects)
        attempts.append({"source": source, "attempt": 1, "ok": True,
                         "rows": raw_rows, "candidates": len(rows),
                         "band_rejects": len(temp_rejects),
                         "duration_s": round(clock() - t_att, 2)})
        if meta is not None:
            meta["source"] = source
        print(f"SOURCE-SELECTED source={source} attempt=1 "
              f"candidates={len(rows)} raw_rows={raw_rows}")
        return rows

    # --- All sources failed: aggregate, never pretend "no candidates" ---
    parts = []
    for source in ("sina", "eastmoney", "tencent"):
        parts.append(f"{source}: {last_errors.get(source, 'failed')}")
    detail = "; ".join(parts)
    raise ScreenSourceError("all", detail, attempts=attempts)

def fetch_minute_live(code6, today, datestr, refresh=False):
    """Today's 10-min bars via akshare (Sina) as {timestamp: close}.
    Cache file format matches screen_live ({"code","rows":[...]}); a
    cached doc is reused only when it already contains today's 14:30
    bar (intraday runs before 14:30 must not poison the cache)."""
    os.makedirs(os.path.join(MINUTE_DIR, datestr), exist_ok=True)
    path = os.path.join(MINUTE_DIR, datestr, f"{code6}.json")
    if not refresh and os.path.exists(path):
        doc = hc.load_json(path, {}) or {}
        rows = doc.get("rows") or []
        if any(str(r.get("day")) == f"{today} 14:30:00" for r in rows):
            return {str(r["day"]): float(r["close"]) for r in rows}
    import akshare as ak

    df = ak.stock_zh_a_minute(symbol=_prefix(code6), period="10", adjust="")
    rows = []
    bars = {}
    for _, r in df.iterrows():
        day = str(r["day"])
        rows.append({"day": day, "open": float(r["open"]), "close": float(r["close"]),
                     "high": float(r["high"]), "low": float(r["low"])})
        bars[day] = float(r["close"])
    hc.save_json(path, {"code": code6, "rows": rows})
    return bars


def minute_with_1430(code6, today, datestr, minute_fn, sleep_fn, attempts=3):
    """Fetch minute bars, retrying (60s apart) until the 14:30 bar
    exists -- the screen starts at 14:31 and Sina may lag a minute."""
    bars = {}
    for i in range(attempts):
        bars = minute_fn(code6, today, datestr, refresh=(i > 0))
        if f"{today} 14:30:00" in bars:
            return bars
        if i < attempts - 1:
            print(f"  minute {code6}: 14:30 bar not yet present "
                  f"(attempt {i + 1}/{attempts}); waiting 60s")
            sleep_fn(60)
    return bars


# ---------------------------------------------------------------------------
# Screen core (funnel schema identical to screen_live.py)
# ---------------------------------------------------------------------------

def _funnel_entry(g, stage, outcome, reason=None, rank=None, gain_1430=None,
                  prev_close=None, detail=None):
    return {"code": g["code"], "name": g["name"], "market": g.get("market")
            or hc.market_of(g["code"]), "is_st": g.get("is_st", False),
            "stage": stage, "outcome": outcome, "reason": reason,
            "rank": rank,
            "gain_close": (round(g["trade"] / g["settlement"] - 1, 4)
                           if g.get("settlement") else None),
            "gain_1430": gain_1430, "close": g.get("trade"),
            "prev_close": prev_close, "detail": detail, "tie_break": None}


PREFETCH_CAP_S = 240  # serial day-before-close prefetch budget (s)


def run_screen(today, gainers_fn=None, minute_fn=None, close_fn=None,
               sleep_fn=None, days=None):
    """Run the intraday funnel for `today`. Returns the screen doc
    (same schema as screen_live.py) or None on a non-trading day."""
    live_closes = close_fn is None
    minute_fn = minute_fn or fetch_minute_live
    close_fn = close_fn or hc.daily_closes
    sleep_fn = sleep_fn or time.sleep
    days = days if days is not None else hc.load_calendar()
    if not hc.is_trading_day(today, days):
        print(f"NON_TRADING_DAY {today}")
        return None
    datestr = today.replace("-", "")
    prev = hc.prev_trading_day(today, days)
    prev2 = hc.prev_trading_day(prev, days)
    t0 = time.time()
    print(f"Intraday screen {today} (prev {prev}, prev2 {prev2})")

    band_rejects = []
    if gainers_fn is None or gainers_fn is fetch_gainers:
        gainers_meta = {}
        gainers = fetch_gainers(band_rejects, sleep_fn=sleep_fn,
                                meta=gainers_meta)
        gainers_source = gainers_meta.get("source") or "unknown"
        source_attempts = gainers_meta.get("attempts") or []
    else:
        gainers = gainers_fn(band_rejects)
        gainers_source = "injected"
        source_attempts = [{"source": "injected", "ok": True,
                            "candidates": len(gainers)}]
    print(f"Gainers +3..+9.9%: {len(gainers)} (band rejects {len(band_rejects)}) "
          f"source={gainers_source} [{time.time() - t0:.0f}s]")
    funnel = {}
    for g in band_rejects:
        funnel[g["code"]] = _funnel_entry(g, "band", "rejected",
                                          "gain_out_of_band",
                                          detail=g.get("detail"))
    for g in gainers:
        funnel[g["code"]] = _funnel_entry(g, "ab", "pending")

    # BJ excluded at screen (Taro 2026-12-07). Recorded in the funnel
    # with reason bj_excluded, never silently dropped.
    bj_kept, bj_excluded = [], 0
    for g in gainers:
        if _is_bj(g["code"]):
            bj_excluded += 1
            funnel[g["code"]] = _funnel_entry(
                g, "bj", "rejected", "bj_excluded",
                detail="Beijing Stock Exchange excluded at screen")
        else:
            bj_kept.append(g)
    gainers = bj_kept
    if bj_excluded:
        print(f"BJ excluded at screen: {bj_excluded} "
              f"[{time.time() - t0:.0f}s]")

    # ST excluded at screen (2026-12-07): the buy gate already skips ST,
    # so scoring an ST stock only wastes a top-10 slot and UZI time.
    # Recorded in the funnel with reason st_excluded, never silently
    # dropped. The buy-time ST gate stays as a second line of defence.
    st_kept, st_excluded = [], 0
    for g in gainers:
        if g.get("is_st", "ST" in str(g.get("name", "")).upper()):
            st_excluded += 1
            funnel[g["code"]] = _funnel_entry(
                g, "st", "rejected", "st_excluded",
                detail="ST excluded at screen (buy gate also excludes ST)")
        else:
            st_kept.append(g)
    gainers = st_kept
    if st_excluded:
        print(f"ST excluded at screen: {st_excluded} "
              f"[{time.time() - t0:.0f}s]")

    stages = {"gainers_3_9.9": len(gainers), "bj_excluded": bj_excluded,
              "st_excluded": st_excluded,
              "pass_ab": 0, "no_daily_data": 0, "prefetch_capped": 0,
              "minute_failed": 0, "validated": 0, "no_1430_bar": 0,
              "fail_ma5": 0, "fail_gain1430": 0}

    # Yesterday's close comes free from Sina (`settlement`); only the
    # day-before close needs daily data. Prefetch it serially for
    # codes missing it in cache (threaded akshare daily fetches
    # segfault on this machine -- verified 2026-12-07; serial with a
    # 240s cap keeps the 14:40 target safe). Fetch range ends at
    # yesterday so no partial today-bar poisons the cache.
    capped_codes = set()
    if live_closes:
        # Fetch highest-gain codes first so the cap, if hit, bites the
        # lowest gains (least likely to reach the top 10). Nightly
        # warm_daily_cache.py normally makes `need` empty.
        pct_of = {g["code"]: g.get("changepercent") or 0 for g in gainers}
        need = sorted(
            (g["code"] for g in gainers if prev2 not in hc.load_daily(g["code"])),
            key=lambda c: -pct_of.get(c, 0))
        fetched = 0
        for i, code in enumerate(need):
            if time.time() - t0 > PREFETCH_CAP_S:
                capped_codes = set(need[i:])
                print(f"Prefetch cap hit at {fetched}/{len(need)} codes "
                      f"[{time.time() - t0:.0f}s]; rest -> prefetch_capped")
                break
            hc.fetch_daily_rows(code, prev2, prev)
            fetched += 1
        if need:
            print(f"Prefetched day-before closes for {fetched}/{len(need)} codes "
                  f"[{time.time() - t0:.0f}s]")

    candidates = []
    for g in gainers:
        code, settle, trade = g["code"], g["settlement"], g["trade"]
        fe = funnel[code]
        if trade <= settle:
            fe.update(stage="ab", outcome="rejected", reason="not_up_today",
                      prev_close=settle,
                      detail=f"trade {trade} <= yesterday close {settle}")
            continue
        if live_closes:
            cached = hc.load_daily(code)
            c_prev = settle
            cached_prev = (cached.get(prev) or {}).get("close")
            if cached_prev is not None and abs(cached_prev - settle) > 0.011:
                print(f"CLOSE-WARN {code}: settlement {settle} != cached "
                      f"{prev} close {cached_prev}; using cached")
                c_prev = cached_prev
            c_prev2 = (cached.get(prev2) or {}).get("close")
        else:
            c_prev, c_prev2 = close_fn(code, prev, prev2)
        if c_prev is None or c_prev2 is None or c_prev <= 0 or c_prev2 <= 0:
            if code in capped_codes:
                stages["prefetch_capped"] += 1
                fe.update(stage="ab", outcome="rejected",
                          reason="prefetch_capped",
                          detail=f"day-before close not fetched: {PREFETCH_CAP_S}s "
                                 f"prefetch cap hit (not a data outage)")
            else:
                stages["no_daily_data"] += 1
                fe.update(stage="ab", outcome="rejected", reason="no_daily_data",
                          detail=f"daily closes missing for {prev}/{prev2}")
            continue
        if c_prev > c_prev2:
            fe.update(stage="ab", outcome="rejected", reason="not_first_day_up",
                      prev_close=c_prev,
                      detail=f"yesterday {c_prev} > day-before {c_prev2}")
            continue
        fe.update(stage="minute", outcome="pending", prev_close=c_prev)
        candidates.append({**g, "is_st": g.get("is_st", "ST" in g["name"].upper()),
                           "prev_close": c_prev, "prev2_close": c_prev2})
    stages["pass_ab"] = len(candidates)
    print(f"First-day-up pass: {len(candidates)} [{time.time() - t0:.0f}s]")

    # Minute bars: parallel first pass (4 threads, like screen_live),
    # then 60s-spaced retries for codes still missing the 14:30 bar.
    minute_bars = {}
    minute_errors = {}

    def _fetch_minute(code, refresh=False):
        try:
            return code, minute_fn(code, today, datestr, refresh=refresh), None
        except Exception as e:  # noqa: BLE001
            return code, None, e

    if candidates:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=4) as ex:
            for code, bars, err in ex.map(_fetch_minute,
                                          [c["code"] for c in candidates]):
                if err is not None:
                    minute_errors[code] = err
                else:
                    minute_bars[code] = bars
        for attempt in range(2):
            missing = [c["code"] for c in candidates
                       if c["code"] not in minute_errors
                       and f"{today} 14:30:00" not in minute_bars.get(c["code"], {})]
            if not missing:
                break
            print(f"Minute retry {attempt + 1}: {len(missing)} codes missing "
                  f"14:30 bar; waiting 60s [{time.time() - t0:.0f}s]")
            sleep_fn(60)
            with ThreadPoolExecutor(max_workers=4) as ex:
                for code, bars, err in ex.map(
                        lambda cd: _fetch_minute(cd, refresh=True), missing):
                    if err is not None:
                        minute_errors[code] = err
                    else:
                        minute_bars[code] = bars
    print(f"Minute bars ready for {len(minute_bars)} codes "
          f"[{time.time() - t0:.0f}s]")

    validated = []
    for c in candidates:
        code = c["code"]
        fe = funnel[code]
        if code in minute_errors:
            stages["minute_failed"] += 1
            fe.update(stage="minute", outcome="rejected", reason="minute_failed",
                      detail=str(minute_errors[code])[:120])
            continue
        bars = minute_bars.get(code, {})
        day = sorted((ts, v) for ts, v in bars.items() if ts.startswith(today))
        idx = next((i for i, (ts, _) in enumerate(day)
                    if ts == f"{today} 14:30:00"), None)
        if idx is None or idx < 5:
            stages["no_1430_bar"] += 1
            fe.update(stage="minute", outcome="rejected", reason="no_1430_bar",
                      detail=f"14:30 bar missing or <6 bars through it "
                             f"(have {len(day)} bars today)")
            continue
        closes = [v for _, v in day[: idx + 1]]
        ma_now = sum(closes[-5:]) / 5
        ma_prev = sum(closes[-6:-1]) / 5
        close_1430 = closes[-1]
        gain1430 = close_1430 / c["prev_close"] - 1
        fe["gain_1430"] = round(gain1430, 4)
        if not (ma_now > ma_prev and close_1430 > ma_now):
            stages["fail_ma5"] += 1
            fe.update(stage="minute", outcome="rejected", reason="fail_ma5",
                      detail=f"MA5 {ma_now:.3f} vs prev bar {ma_prev:.3f}, "
                             f"close1430 {close_1430}")
            continue
        if not (0.03 <= gain1430 <= 0.099):
            stages["fail_gain1430"] += 1
            fe.update(stage="minute", outcome="rejected", reason="fail_gain1430",
                      detail=f"gain1430 {gain1430 * 100:.2f}% outside [3, 9.9]")
            continue
        fe.update(stage="validated", outcome="pending")
        validated.append({**c, "gain1430": gain1430, "ma5_1430": ma_now,
                          "close_1430": close_1430})
    stages["validated"] = len(validated)
    validated.sort(key=lambda x: (-x["gain1430"], x["code"]))
    top10 = validated[:10]
    for rank, c in enumerate(validated, 1):
        fe = funnel[c["code"]]
        fe["rank"] = rank
        # Record the tie-break basis when the recorded (4dp) 14:30 gain
        # ties a neighbour, so a tied rank can be audited later.
        tied = [o["code"] for o in validated
                if o is not c and round(o["gain1430"], 4) == round(c["gain1430"], 4)]
        if tied:
            fe["tie_break"] = {
                "basis": "full-precision gain1430 desc, then code asc",
                "gain1430_full": c["gain1430"], "tied_with": tied}
        if rank <= 10:
            fe.update(outcome="selected", reason=None)
        else:
            fe.update(outcome="rejected", reason="ranked_below_top10")
    print(f"Validated: {len(validated)}; top10: "
          f"{[(c['code'], round(c['gain1430'] * 100, 2)) for c in top10]} "
          f"[{time.time() - t0:.0f}s]")

    def top_entry(c):
        return {"code": c["code"], "name": c["name"], "market": c["market"],
                "gain_close": round(c["trade"] / c["prev_close"] - 1, 4),
                "gain_1430": round(c["gain1430"], 4),
                "buy_price_1430": c["close_1430"], "is_st": c["is_st"],
                "close": c["trade"], "prev_close": c["prev_close"],
                "ma5_1430": round(c["ma5_1430"], 3)}

    doc = {
        "date": today,
        "prev_date": prev,
        "prev2_date": prev2,
        "screened_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "intraday_1431",
        "rule": RULE,
        "coverage_note": BJ_COVERAGE_NOTE,
        "gainers_source": gainers_source,
        "source_attempts": source_attempts,
        "stages": stages,
        "top10": [top_entry(c) for c in top10],
        "validated": [top_entry(c) for c in validated],
        "funnel": list(funnel.values()),
    }
    return doc


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    today = args.date or datetime.now(CST).date().isoformat()
    hc.install_run_log("screen", today.replace("-", ""), today, "intraday")
    doc = run_screen(today)
    if doc is None:
        return 0
    out = os.path.join(BASE, f"screen_{today.replace('-', '')}.json")
    hc.save_json(out, doc)
    print(f"Wrote {out} (top10={len(doc['top10'])}, stages={doc['stages']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
