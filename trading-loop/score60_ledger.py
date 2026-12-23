#!/usr/bin/env python3
"""60分以上胜率台账（2026-12-22 Taro要求）：只记录不买，买入点仍>65。
口径与校准增补一致：假设评分日面板价买入，次日按止损/目标/收盘卖出，
同日双触按止损，不计费。次日日线本地缓存优先，腾讯K线兜底。
输出 goal hidden_files/score60_ledger.json/.md，供看板空间刷新读取。"""
import glob, json, os, re, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HIDDEN = os.path.expanduser(
    "~/workspace/goals/gametrader-simulated-a-share-trading/hidden_files")
CACHE = os.path.join(HERE, "backtest_cache", "daily")


def daily_rows(code, market):
    p = os.path.join(CACHE, code + ".json")
    rows = []
    if os.path.exists(p):
        try:
            rows = json.load(open(p)).get("rows", [])
        except Exception:
            rows = []
    return rows


def tencent_rows(code, market):
    sym = ("sh" if market == "SH" else "sz") + code
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param="
           f"{sym},day,,,320,qfq")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        d = json.loads(urllib.request.urlopen(req, timeout=15).read())
        node = d["data"][sym]
        bars = node.get("qfqday") or node.get("day") or []
        return [{"date": b[0], "open": float(b[1]), "close": float(b[2]),
                 "high": float(b[3]), "low": float(b[4])} for b in bars]
    except Exception:
        return []


def tencent_today(code, market):
    sym = ("sh" if market == "SH" else "sz") + code
    try:
        req = urllib.request.Request("https://qt.gtimg.cn/q=" + sym,
                                     headers={"User-Agent": "Mozilla/5.0"})
        text = urllib.request.urlopen(req, timeout=15).read().decode(
            "gbk", "ignore")
        f = text.split('"')[1].split("~")
        if len(f) < 35 or f[2] != code:
            return None
        dt = f[30]
        return {"date": f"{dt[0:4]}-{dt[4:6]}-{dt[6:8]}",
                "open": float(f[5]), "close": float(f[3]),
                "high": float(f[33]), "low": float(f[34])}
    except Exception:
        return None


def next_bar(code, market, date):
    rows = [r for r in daily_rows(code, market) if r["date"] > date]
    if rows:
        return rows[0], "cache"
    rows = [r for r in tencent_rows(code, market) if r["date"] > date]
    if rows:
        return rows[0], "tencent"
    bar = tencent_today(code, market)
    if bar and bar["date"] > date:
        return bar, "tencent_today"
    return None, None


def settle(buy, stop, target, bar):
    if bar is None or not buy:
        return None, None, None
    if stop and bar["low"] <= stop:
        px, why = stop, "stop"
    elif target and bar["high"] >= target:
        px, why = target, "target"
    else:
        px, why = bar["close"], "close"
    return px, why, round((px / buy - 1) * 100, 2)


def collect():
    out = []
    for f in sorted(glob.glob(os.path.join(HIDDEN, "afternoon_2*.json"))):
        if "_mx_" in f or "lock" in f:
            continue
        d = json.load(open(f))
        for s in d.get("stocks", []):
            if (s.get("score") or 0) >= 60:
                bar, src = next_bar(s["code"], s.get("market", ""), d["date"])
                # 次日须紧邻：与评分日相差>5天视为数据缺口未结算
                if bar:
                    from datetime import date as _d
                    gap = (_d.fromisoformat(bar["date"])
                           - _d.fromisoformat(d["date"])).days
                    if gap > 5:
                        bar, src = None, None
                px, why, ret = settle(s.get("panel_price"), s.get("stop"),
                                      s.get("target"), bar)
                out.append({
                    "date": d["date"], "code": s["code"], "name": s["name"],
                    "score": s["score"], "coverage": s.get("coverage"),
                    "buyPrice": s.get("panel_price"), "stop": s.get("stop"),
                    "target": s.get("target"),
                    "band": "60-65" if s["score"] <= 65 else ">65",
                    "nextDate": bar["date"] if bar else None,
                    "nextOpen": bar["open"] if bar else None,
                    "nextHigh": bar["high"] if bar else None,
                    "nextLow": bar["low"] if bar else None,
                    "nextClose": bar["close"] if bar else None,
                    "exitPrice": px, "exitReason": why, "returnPct": ret,
                    "settled": ret is not None, "dataSource": src,
                })
    return out


def summarize(rows):
    def agg(rs):
        done = [r for r in rs if r["settled"]]
        wins = [r for r in done if r["returnPct"] > 0]
        return {"samples": len(rs), "settled": len(done),
                "wins": len(wins),
                "winRate": round(len(wins) / len(done) * 100, 1) if done else None,
                "avgReturnPct": round(sum(r["returnPct"] for r in done)
                                      / len(done), 2) if done else None}
    return {"all60": agg(rows),
            "band6065": agg([r for r in rows if r["band"] == "60-65"]),
            "band65plus": agg([r for r in rows if r["band"] == ">65"])}


def main():
    rows = collect()
    data = {"note": "60分以上只记录不买；买入点不变（>65才买）。"
                    "假设面板价买入、次日止损/目标/收盘卖出，双触按止损，不计费。",
            "summary": summarize(rows), "rows": rows}
    with open(os.path.join(HIDDEN, "score60_ledger.json"), "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    lines = ["# 60分以上胜率台账（只记录不买，买入点仍>65）", "",
             "| 日期 | 股票 | 分数 | 覆盖率 | 买入价 | 止损 | 目标 | 次日 | 卖出 | 收益 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {r['date']} | {r['name']} {r['code']} | {r['score']} | "
            f"{r['coverage']} | {r['buyPrice']} | {r['stop']} | {r['target']} | "
            f"{r['nextDate'] or '未结算'} | "
            f"{(str(r['exitPrice']) + ' ' + str(r['exitReason'])) if r['settled'] else '-'} | "
            f"{str(r['returnPct']) + '%' if r['settled'] else '-'} |")
    lines += ["", "汇总：" + json.dumps(data["summary"], ensure_ascii=False)]
    with open(os.path.join(HIDDEN, "score60_ledger.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print(json.dumps(data["summary"], ensure_ascii=False))
    for r in rows:
        print(r["date"], r["name"], r["score"], r["band"],
              r["nextDate"], r["exitReason"], r["returnPct"])


if __name__ == "__main__":
    main()
