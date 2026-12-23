"""Sandbox tests for late-start protection (2026-12-16 landing).

Reuses test_hybrid_sandbox fakes/deps (temp dirs, zero live orders).
Covers: 14:20 start waits to 14:31 screen; late start screens at once;
duplicate instance blocked by same-day run lock (running + done);
crash-residual lock takeover; watchdog wake/silent cases.
Run: python3 test_late_protection_sandbox.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import test_hybrid_sandbox as th  # noqa: E402  (sets temp env + fakes)
import hybrid_common as hc  # noqa: E402
import afternoon_hybrid as ah  # noqa: E402

CHECKS = []


def chk(name, cond, detail=""):
    CHECKS.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


def driver_run(today, hh, mm):
    fake_mx = th.FakeMX(quotes=th.DRIVER_QUOTES, enabled=True)
    clock = ah.SimClock(datetime.fromisoformat(today).replace(
        hour=hh, minute=mm, tzinfo=hc.CST))
    deps = th.make_driver_deps(today, fake_mx, clock)
    screen_at = []
    orig_screen = deps.screen_fn

    def screen_spy(t):
        screen_at.append(clock.now().strftime("%H:%M"))
        return orig_screen(t)

    deps.screen_fn = screen_spy
    rc = ah.run(today, live=True, deps=deps)
    return rc, screen_at, fake_mx, fake_mx


def lock_doc(datestr):
    return hc.load_json(os.path.join(th.OUT, f"afternoon_run_lock_{datestr}.json"), {})


def main():
    # 1. Normal 14:20 start: waits, screens at 14:31, lock ends done
    rc, screen_at, gt, _mx = driver_run("2026-12-16", 14, 20)
    chk("14:20 start screens at 14:31 (not before)", screen_at == ["14:31"], str(screen_at))
    chk("14:20 start completes rc=0 with buys", rc == 0 and len(gt.placed) > 0,
        f"rc={rc} orders={len(gt.placed)}")
    chk("lock done after run", lock_doc("20261216").get("status") == "done",
        str(lock_doc("20261216")))

    # 2. Duplicate instance same day (done lock): blocked, no screen/orders
    rc2, screen_at2, gt2, _ = driver_run("2026-12-16", 14, 45)
    chk("duplicate after done blocked (no screen, no orders)",
        rc2 == 0 and screen_at2 == [] and gt2.placed == [],
        f"rc={rc2} screen={screen_at2} orders={len(gt2.placed)}")

    # 3. Late start 14:40: screens immediately
    rc3, screen_at3, _gt3, _ = driver_run("2026-12-17", 14, 40)
    chk("late start 14:40 screens immediately", screen_at3 == ["14:40"], str(screen_at3))
    chk("late start completes rc=0", rc3 == 0, f"rc={rc3}")

    # 4. Crash-residual lock (dead pid): takeover, stale archived
    dead = subprocess.run(["true"])
    dead_pid = 999999
    with open(os.path.join(th.OUT, "afternoon_run_lock_20261218.json"), "w") as f:
        json.dump({"date": "2026-12-18", "pid": dead_pid, "status": "running",
                   "phase": "scoring_rank_3",
                   "started_at": "2026-12-18 14:20:01",
                   "heartbeat_at": "2026-12-18 14:38:00"}, f)
    rc4, screen_at4, _gt4, _ = driver_run("2026-12-18", 14, 42)
    stale = [n for n in os.listdir(th.OUT)
             if n.startswith("afternoon_run_lock_20261218.json.stale-")]
    chk("residual lock takeover runs补跑", rc4 == 0 and screen_at4 == ["14:42"],
        f"rc={rc4} screen={screen_at4}")
    chk("residual lock archived + takeover flagged",
        len(stale) == 1 and lock_doc("20261218").get("took_over_residual") is True,
        str(stale))

    # 5. Running lock with live pid: blocked
    with open(os.path.join(th.OUT, "afternoon_run_lock_20261221.json"), "w") as f:
        json.dump({"date": "2026-12-21", "pid": os.getpid(), "status": "running",
                   "phase": "scoring", "started_at": "2026-12-21 14:20:01",
                   "heartbeat_at": "2026-12-21 14:40:00"}, f)
    rc5, screen_at5, gt5, _ = driver_run("2026-12-21", 14, 41)
    chk("running lock (live pid) blocks second instance",
        rc5 == 0 and screen_at5 == [] and gt5.placed == [],
        f"rc={rc5} screen={screen_at5}")

    # --- Watchdog script cases ---
    wd_hidden = os.path.join(th.TMP, "wd_hidden")
    wd_top10 = os.path.join(th.TMP, "wd_top10")
    wd_state = os.path.join(th.TMP, "wd_state")
    for d in (wd_hidden, wd_top10, wd_state):
        os.makedirs(d, exist_ok=True)
    script = os.path.expanduser("~/hooks/scripts/afternoon_watchdog.sh")
    runtime = os.path.expanduser("~/hooks/runtime/hatch_hook_runtime.sh")

    def watchdog(date="20261216", hm="1435", dow="3", state_id="wd-test"):
        env = dict(os.environ,
                   HATCH_HOOK_RUNTIME=runtime, HATCH_HOOK_STATE_DIR=wd_state,
                   HATCH_HOOK_ID=state_id, HATCH_HOOK_DRY_RUN="0",
                   AF_WD_HIDDEN=wd_hidden, AF_WD_TOP10=wd_top10,
                   AF_WD_CAL=os.path.join(th.TOP10, "backtest_cache/calendar.json"),
                   AF_WD_DATE=date, AF_WD_HM=hm, AF_WD_DOW=dow)
        r = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
        out = r.stdout + r.stderr
        if '"decision":"wake"' in out:
            return "wake", out
        if '"decision":"silent"' in out:
            return "silent", out
        return f"error rc={r.returncode}", out

    def wd_lock(date, doc):
        p = os.path.join(wd_hidden, f"afternoon_run_lock_{date}.json")
        if doc is None:
            if os.path.exists(p):
                os.remove(p)
        else:
            with open(p, "w") as f:
                json.dump(doc, f)

    # missing heartbeat on trading day in window -> wake
    wd_lock("20261216", None)
    d, out = watchdog(state_id="wd-missing")
    chk("watchdog missing heartbeat wakes", d == "wake" and "missing" in out, d)
    # throttle: same hook state, 5 min later -> silent
    d, _ = watchdog(hm="1440", state_id="wd-missing")
    chk("watchdog wake throttled (<10min)", d == "silent", d)
    # running lock live pid -> silent
    wd_lock("20261216", {"status": "running", "pid": os.getpid(), "phase": "scoring"})
    d, _ = watchdog(state_id="wd-running")
    chk("watchdog silent when main running", d == "silent", d)
    # done lock -> silent
    wd_lock("20261216", {"status": "done", "pid": dead_pid, "phase": "done"})
    d, _ = watchdog(state_id="wd-done")
    chk("watchdog silent when main done", d == "silent", d)
    # residual dead pid -> wake
    wd_lock("20261216", {"status": "running", "pid": dead_pid, "phase": "scoring"})
    d, out = watchdog(state_id="wd-residual")
    chk("watchdog wakes on crashed residual", d == "wake" and "crashed_residual" in out, d)
    # screen record, no lock -> silent
    wd_lock("20261216", None)
    with open(os.path.join(wd_top10, "screen_20261216.json"), "w") as f:
        f.write("{}")
    d, _ = watchdog(state_id="wd-screen")
    chk("watchdog silent when screen record present", d == "silent", d)
    os.remove(os.path.join(wd_top10, "screen_20261216.json"))
    # non-trading day (2026-12-19 Saturday) -> silent
    d, _ = watchdog(date="20261219", dow="6", state_id="wd-weekend")
    chk("watchdog silent non-trading day", d == "silent", d)
    # outside window -> silent
    d, _ = watchdog(hm="1420", state_id="wd-early")
    chk("watchdog silent before window", d == "silent", d)
    d, _ = watchdog(hm="1455", state_id="wd-late")
    chk("watchdog silent after window", d == "silent", d)

    n_pass = sum(1 for _, ok in CHECKS if ok)
    print(f"\n{n_pass}/{len(CHECKS)} checks passed")
    return 0 if n_pass == len(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(main())
