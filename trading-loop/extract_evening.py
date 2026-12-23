#!/usr/bin/env python3
"""RETIRED 2026-12-07 -- the evening extraction path is replaced by
afternoon_hybrid.py; UZI cache extraction now lives in
hybrid_common.extract_uzi (score/coverage/votes/MA levels/battle_plan/
data_gaps/source_stats). Kept for reference/history only.

Extract the evening UZI results for the screened top 10 into one file.

Usage:
  python3 ~/workspace/uzi-swing-top10/extract_evening.py [YYYY-MM-DD]

Reads screen_YYYYMMDD.json + the UZI cache (synthesis.json / panel.json /
raw_data.json) and writes evening_YYYYMMDD.json + EVENING_YYYYMMDD.md in
~/workspace/uzi-swing-top10/.

Per stock: score, verdict, bulls/bears, coverage, panel price
(buy_zones.youzi.price; falls back to today's close from the screen file --
the youzi zone IS the current price), battle_plan stop/target (parsed from
synthesis.dashboard.battle_plan; derived as price x 0.85 / x 1.25 when the
panel did not emit one), exit triggers. qualifiers = score strictly > 65.
Read-only: never places orders, never touches the repo.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

HOME = Path("/home/hatch")
TOP10_DIR = HOME / "workspace/uzi-swing-top10"
CACHE_DIR = HOME / "workspace/uzi-skill/skills/deep-analysis/scripts/.cache"
CST = timezone(timedelta(hours=8))


def load(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return {}


def parse_yuan(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return round(float(s), 2)
    try:
        return round(float(str(s).replace("¥", "").replace(",", "").strip()), 2)
    except (ValueError, TypeError):
        return None


def extract_data_gaps(cache, raw):
    """Missing dimension names for one stock (留痕): from the cache's
    _data_gaps.json task list, falling back to raw_data _integrity
    missing_* entries. [] when no gap info exists."""
    gaps = load(cache / "_data_gaps.json")
    tasks = gaps.get("tasks") if isinstance(gaps, dict) else None
    if isinstance(tasks, list) and tasks:
        return sorted({t["dim"] for t in tasks
                       if isinstance(t, dict) and t.get("dim")})
    ig = (raw.get("_integrity", {}) or {}) if raw else {}
    dims = set()
    for key in ("missing_critical", "missing_optional", "missing_enrichment"):
        for item in ig.get(key) or []:
            if isinstance(item, dict) and item.get("dim"):
                dims.add(item["dim"])
    return sorted(dims)


def extract_source_stats(stats_doc, ticker, today):
    """Per-source ok/fail counts for one stock's panel run (留痕), from
    _global/source_stats.json runs. Picks the latest run for the ticker
    finished on the screen date (UTC); None when no such run exists."""
    runs = (stats_doc.get("runs") or []) if isinstance(stats_doc, dict) else []
    best = None
    for r in runs:
        if not isinstance(r, dict) or r.get("ticker") != ticker:
            continue
        fin = str(r.get("finished_at") or "")
        if fin[:10] != today:
            continue
        if best is None or fin >= str(best.get("finished_at") or ""):
            best = r
    if best is None:
        return None
    lanes = {}
    for lane, v in (best.get("lanes") or {}).items():
        if not isinstance(v, dict):
            continue
        lanes[lane] = {"calls": v.get("calls"), "ok": v.get("success"),
                       "fail": v.get("failure"), "tripped": bool(v.get("tripped"))}
    return {"finished_at": best.get("finished_at"), "lanes": lanes}


def count_signals(panel):
    bulls = bears = 0
    sd = panel.get("signal_distribution") or panel.get("vote_distribution") or {}
    if isinstance(sd, dict):
        for k, v in sd.items():
            kl = str(k).lower()
            if isinstance(v, (int, float)):
                if "bull" in kl:
                    bulls += int(v)
                elif "bear" in kl:
                    bears += int(v)
    if bulls == 0 and bears == 0:
        for key in ("voters", "panel", "investors", "votes"):
            rows = panel.get(key)
            if isinstance(rows, list):
                for r in rows:
                    if isinstance(r, dict):
                        s = str(r.get("signal", "")).lower()
                        if "bull" in s:
                            bulls += 1
                        elif "bear" in s:
                            bears += 1
                break
    return bulls, bears


def main():
    today = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    d = date.fromisoformat(today)
    datestr = d.strftime("%Y%m%d")
    screen_path = TOP10_DIR / f"screen_{datestr}.json"
    screen = load(screen_path)
    top10 = screen.get("top10", []) if screen else []
    stats_doc = load(CACHE_DIR / "_global" / "source_stats.json")

    results = []
    for item in top10:
        code = item["code"]
        market = item.get("market", "SZ")
        ticker = f"{code}.{market}"
        cache = CACHE_DIR / ticker
        synth = load(cache / "synthesis.json")
        panel = load(cache / "panel.json")
        raw = load(cache / "raw_data.json")
        score = synth.get("overall_score")
        bulls, bears = count_signals(panel) if panel else (None, None)
        coverage = (raw.get("_integrity", {}) or {}).get("coverage_pct") if raw else None
        bz = synth.get("buy_zones", {}) or {}
        youzi = bz.get("youzi") or {}
        panel_price = youzi.get("price")
        if not panel_price:
            # youzi zone IS the current price; fall back to today's close
            panel_price = item.get("close")
        bp = (synth.get("dashboard", {}) or {}).get("battle_plan") or {}
        stop = parse_yuan(bp.get("stop"))
        target = parse_yuan(bp.get("target"))
        entry = parse_yuan(bp.get("entry"))
        bp_source = "panel"
        if panel_price and (stop is None or target is None):
            stop = round(panel_price * 0.85, 2) if stop is None else stop
            target = round(panel_price * 1.25, 2) if target is None else target
            entry = round(panel_price * 0.92, 2) if entry is None else entry
            bp_source = "derived"
        results.append({
            "code": code, "name": item.get("name"), "market": market,
            "score": score, "verdict": synth.get("verdict_label"),
            "bulls": bulls, "bears": bears, "coverage": coverage,
            "data_gaps": extract_data_gaps(cache, raw),
            "source_stats": extract_source_stats(stats_doc, ticker, today),
            "panel_price": panel_price,
            "battle_plan": {"entry": entry, "stop": stop, "target": target,
                            "source": bp_source},
            "exit_triggers": (synth.get("friendly", {}) or {}).get("exit_triggers"),
            "gain_1430": item.get("gain_1430"),
            "gain_close": item.get("gain_close"),
            "is_st": item.get("is_st", False),
            "panel_ok": score is not None,
        })

    qualifiers = [r["code"] for r in results
                  if r["score"] is not None and r["score"] > 65]
    doc = {
        "date": today,
        "screen_file": f"screen_{datestr}.json",
        "generated_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "results": results,
        "qualifiers": qualifiers,
        "summary": {"n_screened": len(top10),
                    "n_scored": sum(1 for r in results if r["panel_ok"]),
                    "n_qualified": len(qualifiers)},
    }
    out_path = TOP10_DIR / f"evening_{datestr}.json"
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [f"# 傍晚 UZI {today}", ""]
    lines.append(f"- 筛选 {len(top10)} 只，跑出分数 {doc['summary']['n_scored']} 只，"
                 f"大于 65 的 {len(qualifiers)} 只：{qualifiers or '无'}")
    lines.append("")
    lines.append("| 股票 | 分数 | 多/空 | 覆盖率 | 面板价 | 止损(×0.85) | 目标(×1.25) | 数据缺口 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in results:
        lines.append("| %s %s | %s | %s/%s | %s | %s | %s | %s | %s |" % (
            r["name"], r["code"],
            r["score"] if r["score"] is not None else "—",
            r["bulls"] if r["bulls"] is not None else "—",
            r["bears"] if r["bears"] is not None else "—",
            ("%s%%" % r["coverage"]) if r["coverage"] is not None else "—",
            r["panel_price"] if r["panel_price"] is not None else "—",
            r["battle_plan"]["stop"] if r["battle_plan"]["stop"] is not None else "—",
            r["battle_plan"]["target"] if r["battle_plan"]["target"] is not None else "—",
            ", ".join(r["data_gaps"]) if r["data_gaps"] else "无"))
    lines.append("")
    md_path = TOP10_DIR / f"EVENING_{datestr}.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"# evening file: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
