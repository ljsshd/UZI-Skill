#!/usr/bin/env python3
"""medium 深打分收盘对照（2026-12-12 Taro 批准决策单三A）。

工作日 16:30 跑：读当天 afternoon 记录的 10 只，逐只用 UZI medium 深度
（全部 20 类数据，含资金流向/情绪）重跑打分，与下午 lite 分数对照，
写 HF/medium_compare_YYYYMMDD.md/.json。只对照、不下单、不改任何交易状态。

护栏：
- 妙想金融数据额度 150 次/天（与下午实盘合计）：从 UZI source_stats.json
  读今日已用调用数（与 review.py 同口径），每只开跑前检查，今日累计
  >=140 次即停（留 10 次余量），剩余记 skipped_quota。
- medium 运行会覆盖 UZI .cache/<ticker> 的 lite 结果：运行前把当天 10 只的
  synthesis.json/panel.json/raw_data.json 快照到
  HF/medium_cache_snapshot_YYYYMMDD/，全部跑完后恢复（finally），
  避免污染次日校准/影子结算。
- 非交易日或当天无 afternoon 记录：安静退出（打印标记，exit 0）。
"""
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402

MX_DAILY_CAP = 150
MX_STOP_AT = 140  # 今日累计达到此数不再开新一只（保守余量）
MEDIUM_TIMEOUT_S = 600
CACHE_FILES = ("synthesis.json", "panel.json", "raw_data.json")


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


def mx_calls_today(today):
    """今日妙想面板调用数（source_stats.json，与 review.py 同口径）。"""
    stats = hc.load_json(os.path.join(hc.CACHE_DIR, "_global",
                                      "source_stats.json"), {}) or {}
    total = 0
    for r in stats.get("runs", []):
        if str(r.get("finished_at", ""))[:10] == today:
            total += (r.get("lanes", {}).get("mx", {}) or {}).get("calls", 0)
    return total


def snapshot_cache(tickers, snap_dir):
    saved = {}
    for t in tickers:
        src_dir = os.path.join(hc.CACHE_DIR, t)
        dst_dir = os.path.join(snap_dir, t)
        os.makedirs(dst_dir, exist_ok=True)
        saved[t] = []
        for fn in CACHE_FILES:
            src = os.path.join(src_dir, fn)
            if os.path.exists(src):
                shutil.copy2(src, os.path.join(dst_dir, fn))
                saved[t].append(fn)
    return saved


def restore_cache(saved, snap_dir):
    for t, files in saved.items():
        dst_dir = os.path.join(hc.CACHE_DIR, t)
        os.makedirs(dst_dir, exist_ok=True)
        for fn in files:
            shutil.copy2(os.path.join(snap_dir, t, fn),
                         os.path.join(dst_dir, fn))


def run_medium(ticker, code):
    env = dict(os.environ)
    _load_env_file(os.path.expanduser("~/.uzi-skill/mx.env"), env)
    _load_env_file(os.path.expanduser("~/.uzi-skill/xq.env"), env)
    out_dir = os.path.join(BASE, code + "_medium")
    os.makedirs(out_dir, exist_ok=True)
    cmd = [hc.VENV_PY, "run.py", ticker, "--swing", "--depth", "medium",
           "--no-browser", "--output-dir", out_dir]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=hc.UZI_DIR, env=env,
                           capture_output=True, text=True,
                           timeout=MEDIUM_TIMEOUT_S)
        return {"rc": p.returncode, "seconds": round(time.time() - t0, 1)}
    except subprocess.TimeoutExpired:
        return {"rc": -1, "seconds": round(time.time() - t0, 1),
                "error": "timeout after %ds" % MEDIUM_TIMEOUT_S}


def main():
    today = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    datestr = today.replace("-", "")
    days = hc.load_calendar()
    if not hc.is_trading_day(today, days):
        print("NON_TRADING_DAY %s" % today)
        return 0
    # Sheet 4 (2026-12-17): hot-list top-2 shadow record rides this
    # existing 16:30 run (no new cron). Record-only; failure is traced
    # inside hot_shadow and must never break the medium comparison.
    try:
        import hot_shadow
        hot_shadow.run(today)
    except Exception as e:  # noqa: BLE001
        print("HOT_SHADOW-WARN %s" % e)
    record = None
    for name in ("afternoon_mx_%s.json" % datestr,
                 "afternoon_%s.json" % datestr):
        record = hc.load_json(os.path.join(hc.OUT_DIR, name))
        if record:
            break
    if not record or not record.get("stocks"):
        print("NO_AFTERNOON_RECORD %s" % today)
        return 0

    stocks = record["stocks"]
    tickers = ["%s.%s" % (s["code"], s["market"]) for s in stocks]
    snap_dir = os.path.join(hc.OUT_DIR,
                            "medium_cache_snapshot_%s" % datestr)
    saved = snapshot_cache(tickers, snap_dir)
    calls_start = mx_calls_today(today)
    rows = []
    stopped_quota = False
    try:
        for s, ticker in zip(stocks, tickers):
            row = {"rank": s.get("rank"), "code": s["code"],
                   "name": s.get("name"), "market": s.get("market"),
                   "lite_score": s.get("score"),
                   "lite_coverage": s.get("coverage"),
                   "lite_bulls": s.get("bulls"), "lite_bears": s.get("bears")}
            if stopped_quota or mx_calls_today(today) >= MX_STOP_AT:
                stopped_quota = True
                row["medium_status"] = "skipped_quota"
                rows.append(row)
                continue
            run = run_medium(ticker, s["code"])
            uzi = hc.extract_uzi(s["code"], s["market"], today)
            row.update({
                "medium_status": "ok" if uzi.get("score") is not None
                                 else "no_score",
                "medium_score": uzi.get("score"),
                "medium_coverage": uzi.get("coverage"),
                "medium_bulls": uzi.get("bulls"),
                "medium_bears": uzi.get("bears"),
                "medium_votes": uzi.get("votes"),
                "medium_seconds": run["seconds"],
                "medium_rc": run["rc"],
            })
            if row["lite_score"] is not None and row["medium_score"] is not None:
                row["diff"] = round(row["medium_score"] - row["lite_score"], 1)
            rows.append(row)
            print("%s %s lite=%s medium=%s" % (
                s["code"], s.get("name"), row["lite_score"],
                row.get("medium_score")))
    finally:
        restore_cache(saved, snap_dir)

    calls_end = mx_calls_today(today)
    doc = {"date": today, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "mx_calls_start": calls_start, "mx_calls_end": calls_end,
           "mx_daily_cap": MX_DAILY_CAP, "mx_stop_at": MX_STOP_AT,
           "quota_note": "source_stats.json 今日 runs 的 mx calls 合计"
                         "（与 review.py 同口径）；开跑前检查，>=%d 停" % MX_STOP_AT,
           "cache_snapshot": snap_dir, "rows": rows}
    json_path = os.path.join(hc.OUT_DIR, "medium_compare_%s.json" % datestr)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)

    lines = ["# medium 深打分对照 %s" % today, "",
             "下午 lite（速判，7 类数据） vs 收盘后 medium（标准，20 类数据）。"
             "只对照不下单。妙想今日调用 %d→%d / %d。" % (
                 calls_start, calls_end, MX_DAILY_CAP), "",
             "| 名次 | 股票 | lite 分 | medium 分 | 差 | lite 覆盖率 | medium 覆盖率 | 多/空(lite) | 多/空(medium) |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append("| %s | %s %s | %s | %s | %s | %s | %s | %s/%s | %s/%s |" % (
            r["rank"], r["name"], r["code"], r["lite_score"],
            r.get("medium_score", r.get("medium_status")),
            r.get("diff", ""), r["lite_coverage"],
            r.get("medium_coverage", ""), r["lite_bulls"], r["lite_bears"],
            r.get("medium_bulls", ""), r.get("medium_bears", "")))
    md_path = os.path.join(hc.OUT_DIR, "medium_compare_%s.md" % datestr)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("WROTE %s %s mx_calls %d->%d" % (md_path, json_path,
                                           calls_start, calls_end))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
