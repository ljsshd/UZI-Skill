"""Afternoon driver for the hybrid loop (approved 2026-12-07).

Timeline (CST, trading days):
  14:31  intraday screen (screen_intraday) -> top 10
  14:34+ UZI lite in screen-rank order, 2-way concurrent since
         2026-12-17 (sheet 4; UZI_SCORE_WORKERS env / --score-workers,
         set 1 to roll back to sequential; Push2 rate-limit -> one
         60s pause before the next batch, then continue)
  14:50  close-exit sweep: sell ALL Day-1 MX holdings (bought previous
         trading day) at market; wait for fills. Frees
         cash before new buys. (Monitor is the 14:55 backstop.)
  14:53-14:58 buys: qualifiers (score>65, coverage>=85, not ST)
         scored by 14:53, score desc, max 3 new holdings,
         sized by position_for_score off post-exit cash. Per-stock
         stop = UZI MA10 (fallback MA20 -> battle_plan stop); target
         = prior-20-day high capped at battle_plan target (fallback
         battle_plan target). Levels are absolute prices fixed at
         scoring; a quote/fill outside [stop, target] skips/flags.
  after  seed MX monitor stop list + levels store; write trace
         afternoon_mx_YYYYMMDD.json/.md (MX only since 2026-12-22,
         GameTrader leg removed by Taro); DECISIONS.md entry.

--live gates ALL orders; default is dry-run (decisions + would-buy /
would-sell + traces marked dry-run, zero orders). MX buys additionally
require mx_api.mx_hybrid_enabled() (flag file; parent flips after the
endpoint re-test PASS). MX sells are never gated by that flag.


Usage: uzi-venv/bin/python afternoon_hybrid.py [--live] [--date YYYY-MM-DD]
       [--skip-uzi]   (replay: extract from existing cache, no panel runs)
Run log: hidden_files/logs/afternoon_YYYYMMDD.log
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(os.path.expanduser("~"),
                                "workspace/uzi-skill/skills/deep-analysis/scripts"))
import hybrid_common as hc  # noqa: E402
import mx_api  # noqa: E402
import screen_intraday  # noqa: E402
from lib.a_share_swing import position_for_score  # noqa: E402

CST = hc.CST
OUT_DIR = hc.OUT_DIR


# ---------------------------------------------------------------------------
# Clock (real for live runs; simulated for sandbox timeline tests)
# ---------------------------------------------------------------------------

class RealClock:
    def now(self):
        return datetime.now(CST)

    def sleep(self, seconds):
        if seconds > 0:
            time.sleep(seconds)

    def sleep_until(self, today, hh, mm):
        target = datetime.combine(date.fromisoformat(today), dtime(hh, mm), tzinfo=CST)
        while True:
            delta = (target - self.now()).total_seconds()
            if delta <= 0:
                return
            time.sleep(min(delta, 30))


class SimClock:
    def __init__(self, start):
        self.t = start

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += timedelta(seconds=seconds)

    def sleep_until(self, today, hh, mm):
        target = datetime.combine(date.fromisoformat(today), dtime(hh, mm), tzinfo=CST)
        if target > self.t:
            self.t = target


def _hm(dt):
    return dt.hour * 60 + dt.minute


def _at(hh_mm):
    return hh_mm[0] * 60 + hh_mm[1]


# ---------------------------------------------------------------------------
# Same-day run lock (late-start protection, 2026-12-16)
#
# The 14:20 early start + 14:35 watchdog mean two instances can exist
# for one trading day (late main task + watchdog补跑). Live runs take
# OUT_DIR/afternoon_run_lock_YYYYMMDD.json atomically (O_EXCL):
#   - lock held by a live pid, or status=done  -> second instance exits
#     (DUPLICATE_RUN_BLOCKED), never double-buys;
#   - lock left by a dead pid (crash / SIGTERM) -> residual: archived
#     to *.stale-<ts> and taken over, so a genuine补跑 is not blocked.
#     Takeover re-runs are still guarded by the buy phase's already-held
#     and max-3-holdings checks, and by the 14:53 scored-by cutoff.
# The lock doubles as the watchdog heartbeat: phase/heartbeat_at are
# refreshed at each stage. Dry-run/replay takes no lock (no orders).
# ---------------------------------------------------------------------------

def _lock_path(datestr):
    return os.path.join(OUT_DIR, f"afternoon_run_lock_{datestr}.json")


def _pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


class RunLock:
    def __init__(self, today, datestr, clock):
        self.today = today
        self.path = _lock_path(datestr)
        self.clock = clock
        self.acquired = False
        self.took_over = False

    def _write_new(self):
        now = self.clock.now()
        doc = {"date": self.today, "pid": os.getpid(), "status": "running",
               "phase": "started",
               "started_at": now.strftime("%Y-%m-%d %H:%M:%S"),
               "heartbeat_at": now.strftime("%Y-%m-%d %H:%M:%S"),
               "took_over_residual": self.took_over}
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        self.acquired = True

    def acquire(self):
        """True if this instance may run; False if blocked as duplicate."""
        os.makedirs(OUT_DIR, exist_ok=True)
        try:
            self._write_new()
            return True
        except FileExistsError:
            pass
        existing = hc.load_json(self.path, {}) or {}
        status = existing.get("status")
        pid = existing.get("pid")
        if status == "done" or _pid_alive(pid):
            print(f"DUPLICATE_RUN_BLOCKED {self.today}: lock status={status} "
                  f"pid={pid} phase={existing.get('phase')} "
                  f"started_at={existing.get('started_at')} -- another "
                  f"instance is running or already finished today; "
                  f"exiting without orders")
            return False
        # Residual lock from a crashed/killed instance: archive + take over.
        stale = self.path + ".stale-" + self.clock.now().strftime("%H%M%S")
        try:
            os.replace(self.path, stale)
        except OSError:
            pass
        self.took_over = True
        print(f"RUN_LOCK_TAKEOVER {self.today}: residual lock from dead "
              f"pid={pid} phase={existing.get('phase')} archived to "
              f"{os.path.basename(stale)}; this instance takes over")
        try:
            self._write_new()
            return True
        except FileExistsError:
            print(f"DUPLICATE_RUN_BLOCKED {self.today}: lock re-taken by "
                  f"another instance during takeover; exiting")
            return False

    def beat(self, phase):
        if not self.acquired:
            return
        try:
            doc = hc.load_json(self.path, {}) or {}
            if doc.get("pid") != os.getpid():
                return
            doc["phase"] = phase
            doc["heartbeat_at"] = self.clock.now().strftime("%Y-%m-%d %H:%M:%S")
            hc.save_json(self.path, doc)
        except Exception:  # noqa: BLE001 - heartbeat must never break trading
            pass

    def finish(self, exit_code):
        if not self.acquired:
            return
        try:
            doc = hc.load_json(self.path, {}) or {}
            if doc.get("pid") != os.getpid():
                return
            doc["status"] = "done"
            doc["phase"] = "done"
            doc["exit_code"] = exit_code
            doc["finished_at"] = self.clock.now().strftime("%Y-%m-%d %H:%M:%S")
            doc["heartbeat_at"] = doc["finished_at"]
            hc.save_json(self.path, doc)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# Live UZI runner
# ---------------------------------------------------------------------------

def _load_env_file(path, env):
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass


def run_uzi_live(ticker, code):
    env = dict(os.environ)
    _load_env_file(os.path.expanduser("~/.uzi-skill/mx.env"), env)
    _load_env_file(os.path.expanduser("~/.uzi-skill/xq.env"), env)
    out_dir = os.path.join(BASE, code)
    os.makedirs(out_dir, exist_ok=True)
    cmd = [hc.VENV_PY, "run.py", ticker, "--swing", "--depth", "lite",
           "--no-browser", "--output-dir", out_dir]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=hc.UZI_DIR, env=env, capture_output=True,
                           text=True, timeout=240)
        out = (p.stdout or "") + (p.stderr or "")
        return {"rc": p.returncode, "seconds": round(time.time() - t0, 1),
                "rate_limited": "Push2RateLimitError" in out,
                "tail": out[-300:]}
    except subprocess.TimeoutExpired:
        return {"rc": -1, "seconds": round(time.time() - t0, 1),
                "rate_limited": False, "tail": "timeout after 240s"}


def seed_stop_lists_live():
    """Refresh the MX monitor stop list from holdings + levels.

    Returns a structured result per script so the afternoon trace
    records seeding success/failure without log-diving (2026-12-07).
    """
    result = {}
    for script in ("watch_stops_mx.py",):
        try:
            p = subprocess.run(["python3", os.path.join(BASE, script), "--check-only"],
                               capture_output=True, text=True, timeout=180)
            print(f"STOP-SEED {script}: rc={p.returncode} "
                  f"{(p.stdout or '').strip()[-200:]}")
            if p.returncode != 0:
                print(f"STOP-SEED-WARN {script} stderr: {(p.stderr or '')[:200]}")
            result[script] = {"ok": p.returncode == 0, "rc": p.returncode,
                              "detail": (p.stdout or "").strip()[-200:]
                              if p.returncode == 0 else (p.stderr or "")[:200]}
        except Exception as e:  # noqa: BLE001
            print(f"STOP-SEED-WARN {script} failed: {e}")
            result[script] = {"ok": False, "rc": None, "detail": str(e)[:200]}
    return result


# ---------------------------------------------------------------------------
# Dependencies (injectable for sandbox tests)
# ---------------------------------------------------------------------------

def score_workers_from_env():
    """Concurrent UZI scoring lanes (sheet 4, 2026-12-17): default 2,
    UZI_SCORE_WORKERS=1 rolls back to sequential. Clamped 1..3 --
    the agreed ladder is 1->2->3 with rate-limit observation, never
    straight to 10."""
    try:
        n = int(os.environ.get("UZI_SCORE_WORKERS", "2"))
    except ValueError:
        n = 2
    return max(1, min(3, n))


# Weight-shadow groups (sheet 4): record-only variant, official panel
# weights untouched. Youzi = F-group A-share swing voters; fundamental
# = B growth + E China value voters (a_share_swing.ACTIVE_IDS groups).
YOUZI_IDS = {"zhang_mz", "sun_ge", "fang_xx", "jiao_yy", "mao_lb",
             "zuoshou", "chen_xq", "xiao_ey", "ghzw"}
FUNDAMENTAL_IDS = {"oneill", "lynch", "fengliu", "xiezhiyu"}


def weight_shadow(votes):
    """Shadow reweighting from per-voter scores: youzi x1.5,
    fundamental x0.5, others x1 (skipped/None voters excluded).
    NOTE: official overall = fund_score*0.6 + consensus*0.4, not a
    voter mean, so this is a relative variant for later calibration,
    never a buy input."""
    groups = {"youzi": [], "fundamental": [], "other": []}
    for v in votes or []:
        sc = v.get("score")
        if sc is None:
            continue
        iid = v.get("investor_id")
        key = ("youzi" if iid in YOUZI_IDS
               else "fundamental" if iid in FUNDAMENTAL_IDS else "other")
        groups[key].append(float(sc))
    weights = {"youzi": 1.5, "fundamental": 0.5, "other": 1.0}
    num = sum(weights[k] * sum(v) for k, v in groups.items())
    den = sum(weights[k] * len(v) for k, v in groups.items())
    return {
        "shadow_score": round(num / den, 1) if den else None,
        "group_means": {k: (round(sum(v) / len(v), 1) if v else None)
                        for k, v in groups.items()},
        "group_n": {k: len(v) for k, v in groups.items()},
        "weights": weights,
        "note": "record-only; official score/weights unchanged",
    }


class Deps:
    def __init__(self, clock=None,
                 quotes_fn=None, uzi_runner=None, screen_fn=None,
                 seed_fn=None, mx=None, cache_root=None, extract_fn=None,
                 score_workers=None):
        self.score_workers = (score_workers_from_env()
                              if score_workers is None
                              else max(1, min(3, int(score_workers))))
        self.clock = clock or RealClock()
        self.quotes_fn = quotes_fn or hc.tencent_quotes
        self.uzi_runner = uzi_runner or run_uzi_live
        self.screen_fn = screen_fn or (lambda today: screen_intraday.run_screen(today))
        self.seed_fn = seed_fn or seed_stop_lists_live
        self.mx = mx or mx_api
        self.cache_root = cache_root
        self.extract_fn = extract_fn or (
            lambda code, market, today: hc.extract_uzi(
                code, market, today, cache_root=self.cache_root))


def mx_holdings_with_dates(mx, levels, positions, orders):
    out = []
    for p in positions:
        code6 = p.get("code")
        if not code6 or (p.get("qty") or 0) <= 0:
            continue
        info_date, info_fill = mx.buy_info_for(code6, orders, mx.load_state())
        lv = levels.get(code6) or {}
        out.append({
            "symbol": p.get("symbol") or hc.symbol_of(code6), "code6": code6,
            "name": p.get("name"), "qty": p.get("qty"),
            "available": p.get("available"),
            "fill_price": p.get("cost_price") or info_fill,
            "buy_date": lv.get("buy_date") or info_date,
            "stop": lv.get("stop"), "target": lv.get("target"),
            "score": lv.get("score"),
        })
    return out


# ---------------------------------------------------------------------------
# Close-exit sweep (14:50, MX leg; sells are never flag-gated)
# ---------------------------------------------------------------------------

def _exit_record(leg, today, h, reason, quote, level, order_id, fill_px,
                 fill_qty, status):
    entry = h.get("fill_price")
    pnl = None
    if entry and fill_px and fill_qty:
        pnl = round((fill_px - entry) * fill_qty - hc.sell_fees_est(fill_px * fill_qty), 2)
    slip = slip_pct = None
    if level and fill_px:
        slip = round(fill_px - level, 4)
        slip_pct = round((fill_px / level - 1) * 100, 2)
    return {
        "leg": leg, "date": today, "symbol": h["symbol"], "code6": h["code6"],
        "name": h.get("name"), "buy_date": h.get("buy_date"),
        "entry_price": entry, "exit_time_cst": None, "reason": reason,
        "level": level, "quote": quote, "order_id": order_id,
        "exit_price": fill_px, "exit_qty": fill_qty, "status": status,
        "slippage": slip, "slippage_pct": slip_pct, "pnl": pnl,
    }


def sweep_mx(deps, today, prev_day, live, datestr):
    """Sell Day-1 MX holdings at market. Returns (exits, avail_after_sim)."""
    mx = deps.mx
    bal = mx.mx_balance()
    positions = mx.mx_positions()["positions"]
    orders = mx.mx_orders()
    levels = hc.load_levels("mx")
    holdings = mx_holdings_with_dates(mx, levels, positions, orders)
    avail_sim = bal.get("avail_yuan") or 0.0
    exits = []
    day1 = [h for h in holdings if h["buy_date"] == prev_day and (h["qty"] or 0) > 0]
    print(f"SWEEP MX: {len(day1)} Day-1 holding(s) to exit (holdings {len(holdings)})")
    placed = []
    for h in day1:
        avail = h["available"]
        if avail is None:
            print(f"SWEEP-SKIP MX {h['name']} {h['symbol']}: available unknown -- "
                  "not guessing, monitor/backstop will retry")
            exits.append(_exit_record("mx", today, h, "close_exit_skipped",
                                      None, None, None, None, 0, "skipped_available_unknown"))
            continue
        if avail <= 0:
            print(f"SWEEP-SKIP MX {h['name']} {h['symbol']}: available 0 (T+1?)")
            exits.append(_exit_record("mx", today, h, "close_exit_skipped",
                                      None, None, None, None, 0, "skipped_available_0"))
            continue
        quotes = deps.quotes_fn([h["symbol"]])
        quote = (quotes.get(h["code6"]) or (None,))[0]
        if not live:
            rec = _exit_record("mx", today, h, "close_exit", quote, None,
                               None, quote, int(avail), "dry_run_would_sell")
            rec["exit_time_cst"] = deps.clock.now().strftime("%H:%M:%S")
            exits.append(rec)
            if quote:
                avail_sim += quote * avail - hc.sell_fees_est(quote * avail)
            continue
        price = quote or h["fill_price"] or 0
        # Submit + confirm + void retry (2026-12-14); see mx_api.
        import mx_api as _mx_api
        _clock = {"t": deps.clock.now()}

        def _now_fn():
            return _clock["t"]

        def _sleep_fn(seconds):
            from datetime import timedelta as _td
            _clock["t"] = _clock["t"] + _td(seconds=seconds)
            deps.clock.sleep(seconds)

        result = _mx_api.sell_confirmed(
            mx, h["code6"], price, int(avail),
            now_fn=_now_fn, sleep_fn=_sleep_fn)
        filled = result["outcome"] == "filled"
        rec = _exit_record("mx", today, h, "close_exit", quote, None,
                           result["order_id"], result["fill_price"],
                           result["filled_qty"],
                           "filled" if filled else result["outcome"])
        rec["exit_time_cst"] = deps.clock.now().strftime("%H:%M:%S")
        rec["confirm_outcome"] = result["outcome"]
        rec["order_ids"] = result["order_ids"]
        rec["attempts"] = result["attempts"]
        rec["void_reason"] = result["void_reason"]
        rec["must_sell_tomorrow"] = result["must_sell_tomorrow"]
        exits.append(rec)
        hc.append_exit("mx", datestr, rec)
        if filled:
            hc.drop_level("mx", h["code6"])
            print(f"SWEEP MX sold {h['name']} {h['symbol']} "
                  f"{result['filled_qty']} sh @ {result['fill_price']} "
                  f"attempts={result['attempts']}")
        else:
            print(f"SWEEP MX SELL-UNCONFIRMED {h['name']} {h['symbol']} "
                  f"outcome={result['outcome']} attempts={result['attempts']} "
                  f"orders={result['order_ids']} "
                  f"must_sell_tomorrow={result['must_sell_tomorrow']}")
            if result["must_sell_tomorrow"]:
                lv = dict(hc.load_levels("mx").get(h["code6"]) or {
                    "symbol": h["symbol"], "code6": h["code6"],
                    "name": h.get("name"), "buy_date": h.get("buy_date"),
                    "fill_price": h.get("fill_price"),
                    "stop": h.get("stop"), "target": h.get("target"),
                    "score": h.get("score")})
                lv["must_sell_tomorrow"] = True
                lv["must_sell_reason"] = result["outcome"]
                lv["must_sell_since"] = today
                hc.upsert_level("mx", lv)
    return exits, avail_sim


# ---------------------------------------------------------------------------
# Buy phase (14:53-14:58)
# ---------------------------------------------------------------------------

def _qualifier_gate(s):
    """(is_qualifier, skip_reason, detail) from score/coverage/ST/levels."""
    if s.get("score") is None:
        if s.get("uzi_not_run"):
            return False, "scored_too_late", "UZI not run before the 14:53 cutoff"
        return False, "panel_failed", "UZI panel produced no score"
    if s["score"] <= hc.MIN_SCORE:
        return False, "low_score", f"score {s['score']} <= {hc.MIN_SCORE}"
    cov = s.get("coverage")
    if cov is None or cov < hc.MIN_COVERAGE:
        return False, "low_coverage", f"coverage {cov} < {hc.MIN_COVERAGE} (or missing)"
    if s.get("is_st"):
        return False, "st_excluded", "ST stock excluded"
    if s.get("stop") is None or s.get("target") is None:
        return False, "levels_missing", "stop/target could not be derived"
    return True, None, None


def buy_phase_mx(deps, today, live, datestr, stocks, avail_after,
                 swept_codes=()):
    """MX buys (gated by mx_hybrid_enabled for live orders). Returns
    (buys, decisions_by_code, mx_enabled). swept_codes: holdings
    exited in the sweep (dry-run positions still show them; they must
    not consume slots or spend cap)."""
    mx = deps.mx
    decisions = {}
    buys = []
    enabled = mx.mx_hybrid_enabled()
    bal = mx.mx_balance()
    swept = set(swept_codes)
    positions = [p for p in mx.mx_positions()["positions"] if p.get("code") not in swept]
    orders = mx.mx_orders()
    holdings = mx_holdings_with_dates(mx, hc.load_levels("mx"), positions, orders)
    held = {h["code6"] for h in holdings}
    slots = hc.MAX_HOLDINGS - len(holdings)
    spent, _spent_basis = mx.spent_yuan(positions)
    avail = bal.get("avail_yuan") or 0.0
    if not live and avail_after is not None:
        avail = avail_after
    print(f"BUYS MX: enabled={enabled} avail {avail:.2f} spent {spent:.2f}/{hc.MX_CAP:.0f} "
          f"holdings {len(holdings)}/3 slots {slots}")

    qualifiers = []
    for s in stocks:
        ok, reason, detail = _qualifier_gate(s)
        if not ok:
            decisions[s["code"]] = {"action": "skip", "skip_reason": reason,
                                    "detail": detail, "quote": None, "sizing": None}
            continue
        scored_at = s.get("scored_at")
        if scored_at is None or _hm(scored_at) > _at(hc.BUY_CUTOFF):
            decisions[s["code"]] = {
                "action": "skip", "skip_reason": "scored_too_late",
                "detail": f"scored at {scored_at.strftime('%H:%M:%S') if scored_at else 'never'} "
                          "(cutoff 14:53)", "quote": None, "sizing": None}
            continue
        qualifiers.append(s)
    qualifiers.sort(key=lambda s: -(s["score"] or 0))

    quotes = deps.quotes_fn([hc.symbol_of(s["code"]) for s in qualifiers]) if qualifiers else {}
    placed = []
    for s in qualifiers:
        code = s["code"]
        quote = (quotes.get(code) or (None,))[0]
        if quote is None:
            decisions[code] = {"action": "skip", "skip_reason": "api_error",
                               "detail": "no quote available", "quote": None, "sizing": None}
            continue
        if quote <= s["stop"] or quote >= s["target"]:
            decisions[code] = {
                "action": "skip", "skip_reason": "fill_outside_levels",
                "detail": f"quote {quote} outside [stop {s['stop']}, target {s['target']}]",
                "quote": quote, "sizing": None}
            continue
        if code in held:
            decisions[code] = {"action": "skip", "skip_reason": "slots_full",
                               "detail": "already held", "quote": quote, "sizing": None}
            continue
        if slots <= 0:
            decisions[code] = {"action": "skip", "skip_reason": "slots_full",
                               "detail": "max 3 holdings reached", "quote": quote, "sizing": None}
            continue
        if _hm(deps.clock.now()) > _at(hc.BUY_END):
            decisions[code] = {"action": "skip", "skip_reason": "scored_too_late",
                               "detail": "buy window closed (14:58)", "quote": quote,
                               "sizing": None}
            continue
        sizing = position_for_score(s["score"], hc.MX_CAP, quote)
        shares = sizing.get("shares", 0) or 0
        # 2026-12-23 Taro new rule (min-lot): a qualifier whose minimum
        # lot (100 shares; STAR 科创板 200) exceeds the single-stock
        # cap is still bought at the minimum lot, as long as it fits
        # the remaining total budget (MX_CAP - spent, checked below;
        # over that it stays unaffordable). Supersedes affordability
        # A only at minimum-lot granularity; total cap unchanged.
        min_lot = 200 if code.startswith("688") else 100
        min_lot_override = shares < min_lot
        if min_lot_override:
            shares = min_lot
        cost = shares * quote
        fees = hc.fees_est(cost)
        sizing_rec = {"shares": shares, "cost": round(cost, 2), "fees": round(fees, 2),
                      "tier": sizing.get("label"), "single_pct": sizing.get("single_pct"),
                      "min_lot": min_lot, "min_lot_override": min_lot_override}
        if spent + cost + fees > hc.MX_CAP:
            decisions[code] = {"action": "skip", "skip_reason": "unaffordable",
                               "detail": f"spent+cost+fees {spent + cost + fees:.2f} > cap {hc.MX_CAP:.0f}",
                               "quote": quote, "sizing": sizing_rec}
            continue
        if cost + fees > avail:
            decisions[code] = {"action": "skip", "skip_reason": "unaffordable",
                               "detail": f"cost+fees {cost + fees:.2f} > avail {avail:.2f}",
                               "quote": quote, "sizing": sizing_rec}
            continue
        if not live or not enabled:
            note = "dry-run" if not live else "MX buys disabled (flag off; endpoint re-test PASS pending parent enable)"
            decisions[code] = {"action": "would_buy", "skip_reason": None,
                               "detail": note, "quote": quote, "sizing": sizing_rec}
            buys.append({"code": code, "symbol": hc.symbol_of(code), "name": s["name"],
                         "score": s["score"], "coverage": s.get("coverage"),
                         "quote": quote, "shares": int(shares), "order_id": None,
                         "fill_price": None, "fill_qty": None,
                         "stop": s["stop"], "stop_source": s["stop_source"],
                         "target": s["target"], "target_source": s["target_source"],
                         "status": "dry_run_would_buy" if not live else "mx_disabled_would_buy"})
            spent += cost + fees
            avail -= cost + fees
            slots -= 1
            held.add(code)
            continue
        # Submit + confirm + void retry (2026-12-21 fix 1+3, Taro
        # approved): 3s poll, resubmit only after confirmed void/
        # cancel (<=2, none >=14:56:30), pending >30s cancel-then-
        # resubmit after cancel confirmed. Buy window unchanged.
        import mx_api as _mx_api
        _clock = {"t": deps.clock.now()}

        def _now_fn():
            return _clock["t"]

        def _sleep_fn(seconds):
            from datetime import timedelta as _td
            _clock["t"] = _clock["t"] + _td(seconds=seconds)
            deps.clock.sleep(seconds)

        result = _mx_api.buy_confirmed(
            mx, code, quote, int(shares),
            now_fn=_now_fn, sleep_fn=_sleep_fn)
        filled = result["outcome"] == "filled"
        fill_px = result["fill_price"]  # None unless really filled
        fill_qty = result["filled_qty"]
        outside = bool(fill_px is not None
                       and (fill_px <= s["stop"] or fill_px >= s["target"]))
        rec = {"code": code, "symbol": hc.symbol_of(code),
               "name": s["name"], "score": s["score"],
               "coverage": s.get("coverage"), "quote": quote,
               "shares": int(shares), "order_id": result["order_id"],
               "order_ids": result["order_ids"],
               "attempts": result["attempts"],
               "fill_price": fill_px, "fill_qty": fill_qty,
               "stop": s["stop"], "stop_source": s["stop_source"],
               "target": s["target"], "target_source": s["target_source"],
               "status": "filled" if filled else result["outcome"],
               "confirm_outcome": result["outcome"],
               "void_reason": result["void_reason"],
               "pending_buy": bool(result["pending_buy"]),
               "fill_outside_levels": outside}
        buys.append(rec)
        decisions[code] = {
            "action": "buy" if filled else "buy_unconfirmed",
            "skip_reason": None,
            "detail": (f"order {result['order_id']} filled {fill_qty} @ {fill_px}"
                       if filled else
                       f"BUY-UNCONFIRMED outcome={result['outcome']} "
                       f"orders={result['order_ids']} filled={fill_qty}"),
            "quote": quote, "sizing": sizing_rec}
        if filled:
            if outside:
                print(f"FILL-OUTSIDE-LEVELS MX {s['name']} {code}: fill {fill_px} "
                      f"outside [stop {s['stop']}, target {s['target']}]")
            hc.upsert_level("mx", {
                "symbol": rec["symbol"], "code6": code, "name": s["name"],
                "buy_date": today, "fill_price": fill_px,
                "fill_qty": fill_qty, "stop": s["stop"], "target": s["target"],
                "stop_source": s["stop_source"],
                "target_source": s["target_source"],
                "score": s["score"], "order_id": result["order_id"]})
        else:
            # Fix 3: no fake fill price / formal level. Record
            # pending_buy for next-open watch (fix 4); partial fill
            # keeps its real fill fields alongside.
            print(f"BUY-UNCONFIRMED MX {s['name']} {code}: "
                  f"outcome={result['outcome']} orders={result['order_ids']} "
                  f"filled={fill_qty}/{shares} -- pending_buy recorded, "
                  "next-open watch will resolve")
            hc.upsert_level("mx", {
                "symbol": rec["symbol"], "code6": code, "name": s["name"],
                "buy_date": today, "pending_buy": True,
                "pending_since": today, "quote": quote,
                "shares": int(shares), "fill_price": fill_px,
                "fill_qty": fill_qty, "stop": s["stop"],
                "target": s["target"], "stop_source": s["stop_source"],
                "target_source": s["target_source"], "score": s["score"],
                "order_id": result["order_id"],
                "order_ids": result["order_ids"],
                "confirm_outcome": result["outcome"],
                "void_reason": result["void_reason"]})
        spent += cost + fees
        avail -= cost + fees
        slots -= 1
        held.add(code)

    return buys, decisions, enabled


# ---------------------------------------------------------------------------
# Traces + DECISIONS
# ---------------------------------------------------------------------------

def _stock_trace(s, decision):
    return {
        "code": s["code"], "name": s["name"], "market": s["market"],
        "rank": s.get("rank"), "gain_1430": s.get("gain_1430"),
        "is_st": s.get("is_st"), "score": s.get("score"),
        "verdict": s.get("verdict"), "bulls": s.get("bulls"), "bears": s.get("bears"),
        "coverage": s.get("coverage"), "panel_price": s.get("panel_price"),
        "ma10": s.get("ma10"), "ma20": s.get("ma20"),
        "battle_plan": s.get("battle_plan"),
        "stop": s.get("stop"), "stop_source": s.get("stop_source"),
        "target": s.get("target"), "target_source": s.get("target_source"),
        "prior20h": s.get("prior20h"), "prior20h_source": s.get("prior20h_source"),
        "scored_at": s["scored_at"].strftime("%H:%M:%S") if s.get("scored_at") else None,
        "scored_after_buy_window": s.get("scored_after_buy_window"),
        "uzi_seconds": s.get("uzi_seconds"), "uzi_rc": s.get("uzi_rc"),
        "uzi_error": s.get("uzi_error"),
        "score_workers": s.get("score_workers"),
        "rate_limited": s.get("rate_limited"),
        "weight_shadow": s.get("weight_shadow"),
        "data_gaps": s.get("data_gaps"), "source_stats": s.get("source_stats"),
        "votes": s.get("votes"),
        "decision": decision,
    }


def _write_trace(leg, today, datestr, live, status, screen_doc, stocks,
                 decisions, exits, buys, account, extra):
    prefix = "afternoon_mx"
    skips = [{"code": s["code"], "name": s["name"], "score": s.get("score"),
              "reason": (decisions.get(s["code"]) or {}).get("skip_reason"),
              "detail": (decisions.get(s["code"]) or {}).get("detail")}
             for s in stocks
             if (decisions.get(s["code"]) or {}).get("action") == "skip"]
    doc = {
        "date": today, "leg": leg, "mode": "live" if live else "dry-run",
        "status": status,
        "generated_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "screen": ({"file": f"screen_{datestr}.json",
                    "stages": screen_doc.get("stages"),
                    "top10": screen_doc.get("top10")} if screen_doc else None),
        "stocks": [_stock_trace(s, decisions.get(s["code"])) for s in stocks],
        "exits": exits, "buys": buys, "skips": skips,
        "account": account, **extra,
    }
    jpath = os.path.join(OUT_DIR, f"{prefix}_{datestr}.json")
    hc.save_json(jpath, doc)
    lines = [f"# 下午混合版记录 {today}（妙想 MX，"
             f"{'实盘模拟' if live else '演练 dry-run'}）", "",
             f"状态：{status}"]
    if extra.get("account_source"):
        lines.append(f"账户数据来源：{extra['account_source']}")
    if leg == "mx":
        lines.append(f"MX 买入开关：{'开' if extra.get('mx_enabled') else '关（等端点复测通过后由主控开启）'}")
    lines += ["", "## 卖出（14:50 收盘前清仓）"]
    if exits:
        for e in exits:
            lines.append(f"- {e['name']} {e['code6']}：{e['reason']}，"
                         f"卖出价 {e.get('exit_price')} × {e.get('exit_qty')}，"
                         f"盈亏 {e.get('pnl')}，状态 {e.get('status')}")
    else:
        lines.append("- 无（没有昨天的持仓要卖）")
    lines += ["", "## 买入"]
    if buys:
        for b in buys:
            lines.append(f"- {b['name']} {b['code']}：分数 {b['score']}，"
                         f"成交 {b.get('fill_price')} × {b.get('fill_qty')}"
                         f"（{b.get('status')}），止损 {b['stop']}（{b['stop_source']}），"
                         f"目标 {b['target']}（{b['target_source']}）")
    else:
        lines.append("- 无")
    lines += ["", "## 每只股票的决定"]
    for s in stocks:
        d = decisions.get(s["code"]) or {}
        lines.append(f"- {s['name']} {s['code']}：分数 {s.get('score')}，"
                     f"覆盖率 {s.get('coverage')}%，止损 {s.get('stop')}，"
                     f"目标 {s.get('target')} → {d.get('action')}"
                     f"{'（' + str(d.get('skip_reason')) + '：' + str(d.get('detail')) + '）' if d.get('skip_reason') else ''}")
    mpath = os.path.join(OUT_DIR, f"{prefix}_{datestr}.md")
    with open(mpath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"TRACE wrote {jpath} + {mpath}")
    return doc


DECISIONS_ENTRY = """
## 2026-12-07 — 混合版切换：下午买入、次日卖出（止损/目标取自 UZI 每只股票的分析）
- 决策：14:30 筛选 → 10 只跑 UZI → 当天下午买入 >65 且过闸门（覆盖率 ≥85%、非 ST）的股票（最多 3 只）→ 次日卖出：跌到 UZI 的 10 日均线价卖（止损，均线 = 最近 10 天的平均价），涨到前 20 日最高价卖（目标，上限为 UZI battle_plan 目标价），都没碰到则次日收盘前卖。早上不再运行。MX 腿等端点复测通过后开启（复测 2026-12-07 已通过，待主控开启）。
- 决策人：Taro（2026-12-07 10:57 批准）
- 理由：Taro 要求按原版一夜持股法的时间节奏（下午买、次日找高位卖），但止损/目标必须来自 UZI 对每只股票的分析、不能写死百分比；UZI 的 10 日均线是离现价最近的真实支撑（12-04 的 10 只股票全部在现价下方，中位 -7.6%），前 20 日最高价是最近的真实阻力。
- 证据：61 笔纯筛选回测显示任何机械卖法都亏（次日中位：开盘 -1.2%、最高 +2.1%、最低 -4.1%、收盘 -1.5%）；混合版成败完全取决于 >65 过滤能否选出次日强势股。近几日面板分数与次日涨幅呈负相关（r=-0.487），风险已知，第一周胜率台账将验证。
- 取代：2026-12-04 的波段版（15:05 筛选→晚间 UZI→次日 09:31 买→持有 2-4 周，止损 fill×0.85/目标 fill×1.25/T+2 晨卖）自 2026-12-08 起停用。
- 复盘日期：2026-12-11（周五复盘判定 >65 阈值与混合版去留）
"""


def append_decisions_entry():
    path = os.path.join(OUT_DIR, "DECISIONS.md")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        text = "# 决策台账（DECISIONS）\n"
    if "混合版切换：下午买入、次日卖出" in text:
        return False
    with open(path, "a", encoding="utf-8") as f:
        f.write(DECISIONS_ENTRY)
    print("DECISIONS.md: appended hybrid-switch entry")
    return True


# ---------------------------------------------------------------------------
# Main run
# ---------------------------------------------------------------------------

def run(today, live=False, deps=None, skip_uzi=False):
    deps = deps or Deps()
    datestr = today.replace("-", "")
    days = hc.load_calendar()
    if not hc.is_trading_day(today, days):
        print(f"NON_TRADING_DAY {today}")
        return 0
    lock = None
    if live:
        lock = RunLock(today, datestr, deps.clock)
        if not lock.acquire():
            return 0
    try:
        rc = _run_locked(today, live, deps, skip_uzi, lock)
    except BaseException:
        # Crash/kill: leave status=running with our (soon dead) pid so
        # the watchdog / a补跑 can tell residual from still-running.
        raise
    if lock:
        lock.finish(rc)
    return rc


def _run_locked(today, live, deps, skip_uzi, lock):
    datestr = today.replace("-", "")
    days = hc.load_calendar()
    prev_day = hc.prev_trading_day(today, days)
    print(f"Afternoon hybrid {today} ({'LIVE' if live else 'DRY-RUN'}), prev trading day {prev_day}")
    t_start = deps.clock.now()
    exit_code = 0
    status = "ok"

    # --- Preheat / wait for the 14:31 screen (late-start protection) ---
    # Cron now starts 14:20 so scheduler delay is absorbed here; the
    # screen must use 14:30 data, so never screen before 14:31. A late
    # start (>14:31) screens immediately. Preheat is local-only checks
    # (no API/quota spend).
    now_hm = _hm(deps.clock.now())
    if now_hm < _at(hc.SCREEN_AT):
        print(f"PREHEAT started {deps.clock.now().strftime('%H:%M:%S')}, "
              f"waiting until 14:31 to screen (screen uses 14:30 data); "
              f"mx_enabled={deps.mx.mx_hybrid_enabled()}")
        if lock:
            lock.beat("preheat_wait")
    else:
        print(f"LATE_START started {deps.clock.now().strftime('%H:%M:%S')} "
              f"(after 14:31): screening immediately, no wait")

    # --- Screen ---
    screen_doc = None
    stocks = []
    deps.clock.sleep_until(today, *hc.SCREEN_AT)
    if lock:
        lock.beat("screening")
    try:
        screen_doc = deps.screen_fn(today)
        if screen_doc is None:
            print("NON_TRADING_DAY (screen)")
            return 0
        hc.save_json(os.path.join(BASE, f"screen_{datestr}.json"), screen_doc)
        print(f"Screen done: top10={len(screen_doc.get('top10', []))} "
              f"stages={screen_doc.get('stages')}")
        if lock:
            lock.beat("scoring")
    except Exception as e:  # noqa: BLE001
        print(f"SCREEN-ERROR: {e} -- no UZI/buys today; sweep still runs")
        status = "screen_error"
        exit_code = 1

    # --- UZI scoring interleaved with sweep/buys ---
    # Scoring all 10 first would miss the 14:58 buy window whenever UZI
    # takes >19 min total, so: score until 14:50 -> sweep -> score
    # until 14:53 -> buys -> finish scoring (trace/shadow completeness)
    # until 15:00. Stocks never scored are recorded scored_too_late.
    top10 = (screen_doc or {}).get("top10", [])
    rate_pause_used = [False]
    score_idx = [0]
    score_workers = deps.score_workers
    print(f"SCORE_WORKERS={score_workers} "
          f"({'concurrent' if score_workers > 1 else 'sequential'})")

    def score_one(t, rank):
        code, market = t["code"], t["market"]
        ticker = f"{code}.{market}"
        uzi_seconds, uzi_rc, rate_limited = None, None, False
        if not skip_uzi:
            res = deps.uzi_runner(ticker, code)
            uzi_seconds, uzi_rc = res.get("seconds"), res.get("rc")
            rate_limited = bool(res.get("rate_limited"))
            print(f"UZI {ticker} rank {rank}: rc={uzi_rc} {uzi_seconds}s"
                  + (" RATE-LIMITED" if rate_limited else ""))
        uzi = deps.extract_fn(code, market, today)
        stop, stop_src, target, target_src, p20h, p20_src = hc.compute_levels(
            uzi, today, days)
        scored_at = deps.clock.now()
        # Failure trace: when UZI produced no score, surface the
        # pipeline's own error record (_pipeline_fallback.json) in the
        # afternoon trace so the cause is visible without file digging.
        uzi_error = None
        if uzi.get("score") is None:
            fb = hc.load_json(os.path.join(
                deps.cache_root or hc.CACHE_DIR, ticker,
                "_pipeline_fallback.json"), {}) or {}
            if fb.get("error_type") or fb.get("error"):
                uzi_error = {"error_type": fb.get("error_type"),
                             "error": str(fb.get("error"))[:200],
                             "fallback_type": fb.get("fallback_type")}
            elif uzi_rc == -1:
                uzi_error = {"error_type": "Timeout",
                             "error": "UZI run timed out",
                             "fallback_type": None}
        s = {**uzi, "name": t["name"], "rank": rank,
             "gain_1430": t.get("gain_1430"), "is_st": t.get("is_st"),
             "stop": stop, "stop_source": stop_src,
             "target": target, "target_source": target_src,
             "prior20h": p20h, "prior20h_source": p20_src,
             "scored_at": scored_at, "uzi_seconds": uzi_seconds,
             "uzi_rc": uzi_rc, "uzi_error": uzi_error,
             "score_workers": score_workers,
             "rate_limited": rate_limited,
             "weight_shadow": weight_shadow(uzi.get("votes")),
             "scored_after_buy_window":
                 _hm(scored_at) > _at(hc.BUY_CUTOFF)}
        print(f"  {t['name']} {code}: score {s['score']} coverage {s['coverage']} "
              f"stop {stop} ({stop_src}) target {target} ({target_src}) "
              f"scored_at {scored_at.strftime('%H:%M:%S')}"
              + (f" UZI-ERROR {uzi_error['error_type']}: {uzi_error['error']}"
                 if uzi_error else ""))
        return s

    def score_until(limit_hm):
        # Batches of score_workers launched while now < limit; a batch
        # started before the limit finishes after it (same semantics as
        # sequential). Results appended in rank order on this thread.
        # 14:53 cutoff still enforced at buy time via scored_at.
        while score_idx[0] < len(top10) and _hm(deps.clock.now()) < limit_hm:
            batch = top10[score_idx[0]:score_idx[0] + score_workers]
            ranks = list(range(score_idx[0] + 1,
                               score_idx[0] + 1 + len(batch)))
            if len(batch) == 1:
                results = [score_one(batch[0], ranks[0])]
            else:
                with ThreadPoolExecutor(max_workers=len(batch)) as ex:
                    results = list(ex.map(
                        lambda tr: score_one(tr[0], tr[1]),
                        zip(batch, ranks)))
            stocks.extend(results)
            score_idx[0] += len(batch)
            if lock:
                lock.beat(f"scoring_rank_{ranks[-1]}")
            if (any(r.get("rate_limited") for r in results)
                    and not rate_pause_used[0]
                    and score_idx[0] < len(top10)):
                print("UZI rate-limited (Push2): pausing 60s once")
                deps.clock.sleep(60)
                rate_pause_used[0] = True
            elif score_idx[0] < len(top10) and score_workers == 1:
                deps.clock.sleep(25)

    if screen_doc:
        score_until(_at(hc.SWEEP_AT))

    # --- 14:50 close-exit sweep (MX only; GameTrader removed 2026-12-22) ---
    deps.clock.sleep_until(today, *hc.SWEEP_AT)
    if lock:
        lock.beat("sweep")
    mx_exits = []
    mx_avail_after = None
    mx_error = None
    try:
        mx_exits, mx_avail_after = sweep_mx(deps, today, prev_day, live, datestr)
    except Exception as e:  # noqa: BLE001
        mx_error = str(e)
        print(f"MX-ERROR sweep: {e}")
        status = "api_error" if status == "ok" else status
        exit_code = 1

    # --- Score until the 14:53 buyability cutoff, then buys ---
    if screen_doc:
        score_until(_at(hc.BUY_CUTOFF))

    # --- Buys 14:53-14:58 ---
    deps.clock.sleep_until(today, *hc.BUY_START)
    if lock:
        lock.beat("buys")
    mx_buys, mx_decisions, mx_enabled = [], {}, deps.mx.mx_hybrid_enabled()
    if mx_error is None and screen_doc:
        try:
            swept_codes = [e["code6"] for e in mx_exits
                           if e.get("status") in ("filled", "dry_run_would_sell",
                                                  "submitted_unconfirmed")]
            mx_buys, mx_decisions, mx_enabled = buy_phase_mx(
                deps, today, live, datestr, stocks, mx_avail_after,
                swept_codes=swept_codes)
        except Exception as e:  # noqa: BLE001
            mx_error = str(e)
            print(f"MX-ERROR buys: {e}")
            exit_code = 1

    # --- Finish scoring (trace/shadow completeness), record late decisions ---
    if screen_doc:
        score_until(_at((15, 0)))
        for i in range(score_idx[0], len(top10)):
            t = top10[i]
            stocks.append({
                "code": t["code"], "market": t["market"], "name": t["name"],
                "rank": i + 1, "gain_1430": t.get("gain_1430"),
                "is_st": t.get("is_st"), "score": None, "verdict": None,
                "bulls": None, "bears": None, "coverage": None,
                "panel_price": None, "ma10": None, "ma20": None,
                "battle_plan": {"entry": None, "stop": None, "target": None,
                                "source": None},
                "stop": None, "stop_source": "missing", "target": None,
                "target_source": "missing", "prior20h": None,
                "prior20h_source": "missing", "scored_at": None,
                "scored_after_buy_window": True,
                "uzi_seconds": None, "uzi_rc": None, "uzi_not_run": True,
                "score_workers": score_workers, "rate_limited": False,
                "weight_shadow": None,
                "uzi_error": {"error_type": "NotRun",
                              "error": "UZI not run before 15:00 "
                                       "(scoring queue ran out of time)",
                              "fallback_type": None},
                "data_gaps": [], "source_stats": None, "votes": []})
            print(f"  {t['name']} {t['code']}: UZI not run before 15:00 (scored_too_late)")
        for s in stocks:
            for dec_map in (mx_decisions,):
                if s["code"] in dec_map:
                    continue
                ok, reason, detail = _qualifier_gate(s)
                if ok:
                    scored_at = s.get("scored_at")
                    if scored_at is None or _hm(scored_at) > _at(hc.BUY_CUTOFF):
                        reason, detail = "scored_too_late", (
                            f"scored at {scored_at.strftime('%H:%M:%S')} (cutoff 14:53)"
                            if scored_at else "not scored by 14:53")
                    else:
                        reason, detail = "scored_too_late", (
                            f"scored at {scored_at.strftime('%H:%M:%S')} (cutoff 14:53)")
                dec_map[s["code"]] = {"action": "skip", "skip_reason": reason,
                                      "detail": detail, "quote": None,
                                      "sizing": None}

    # --- Seed stop lists + traces ---
    stop_seed = deps.seed_fn() or {}
    timing = {"started": t_start.strftime("%H:%M:%S"),
              "finished": deps.clock.now().strftime("%H:%M:%S"),
              "score_workers": score_workers,
              "rate_limited_count": sum(1 for s in stocks
                                        if s.get("rate_limited")),
              "uzi_seconds_total": sum(s.get("uzi_seconds") or 0 for s in stocks)}
    mx_account = None
    try:
        bal = deps.mx.mx_balance()
        mx_account = {"avail": bal.get("avail_yuan"), "total": bal.get("total_yuan")}
    except Exception:  # noqa: BLE001
        pass
    mx_status = ("api_error" if mx_error
                 else "screen_error" if status == "screen_error" else "ok")
    _write_trace("mx", today, datestr, live,
                 mx_status, screen_doc, stocks,
                 mx_decisions, mx_exits, mx_buys, mx_account,
                 {"mx_enabled": mx_enabled, "timing": timing,
                  "stop_seed": stop_seed, "error": mx_error})
    append_decisions_entry()
    print(f"DONE afternoon hybrid {today}: "
          f"MX buys={len(mx_buys)} exits={len(mx_exits)}; status={status} exit={exit_code}")
    return exit_code


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", action="store_true", help="place real (simulated-account) orders")
    ap.add_argument("--date", default=None)
    ap.add_argument("--skip-uzi", action="store_true",
                    help="replay mode: extract from existing UZI cache, no panel runs")
    ap.add_argument("--score-workers", type=int, default=None,
                    help="concurrent UZI scoring lanes 1-3 (default: "
                         "UZI_SCORE_WORKERS env or 2; 1 = sequential rollback)")
    args = ap.parse_args()
    today = args.date or datetime.now(CST).date().isoformat()
    hc.install_run_log("afternoon", today.replace("-", ""), today,
                       "LIVE" if args.live else "DRY-RUN")
    deps = None
    if args.score_workers is not None:
        os.environ["UZI_SCORE_WORKERS"] = str(args.score_workers)
    if args.date and args.date != datetime.now(CST).date().isoformat():
        # Replay of a past/future date: simulated clock so the 14:31 ->
        # 15:00 timeline runs instantly instead of sleeping in real time.
        deps = Deps(clock=SimClock(datetime.combine(
            date.fromisoformat(today), dtime(14, 31), tzinfo=CST)))
    return run(today, live=args.live, deps=deps, skip_uzi=args.skip_uzi)


if __name__ == "__main__":
    sys.exit(main())
