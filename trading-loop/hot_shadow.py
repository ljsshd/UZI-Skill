#!/usr/bin/env python3
"""热点前 1-2 名影子实验（决策空间第 4 单，2026-12-17 Taro 批准）。

每日记录东财人气榜（emappdata stockrank，与已退役 fetch_hotlist.py
同一数据源）前 2 名，只记录、不下单。假想买入价 = 记录时腾讯行情价
（16:30 收盘后运行，即当日收盘价）；止损/目标按原买卖规则公式：
止损 = 10 日均线（均线 = 最近 N 天平均价；缺失/高于现价时退 20 日
均线，再退买入价 x0.85），目标 = 前 20 日最高价（上限买入价 x1.25，
下限买入价 x1.05）。次一交易日结算：盘中同时碰止损和目标按止损
计（与影子台账口径一致），只碰一边按那一边，都没碰按收盘价。
不计手续费/滑点（影子口径，略乐观）。与原选股池对比在周五复盘做。

触发：挂在现有 16:30 medium_compare.py 流程里（交易日检查后、
NO_AFTERNOON_RECORD 退出前，异常只留痕不影响 medium 对照），
不新增 cron。也可手动跑：python3 hot_shadow.py [YYYY-MM-DD]

落盘（goal hidden_files = hc.OUT_DIR）：
  hot_shadow_YYYYMMDD.json/.md  当日记录（含取数失败留痕）
  hot_shadow_ledger.json        全部条目台账（pending -> settled）
取不到数据如实写 fetch_error，绝不编造排名/价格。
"""
import json
import os
import sys
import time
from datetime import date, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import hybrid_common as hc  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0 Safari/537.36"}
TOP_N = 2


def fetch_rank(top_n=TOP_N):
    """Eastmoney popularity rank top_n: [{rank, code, market}]. Raises on failure."""
    import requests
    payload = {"appId": "appId01", "globalId": "786e4c21-70dc-435a-93bb-38",
               "marketType": "", "pageNo": 1, "pageSize": 100}
    last = None
    for _ in range(2):
        try:
            r = requests.post(
                "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
                json=payload, timeout=30, headers=UA)
            data = r.json().get("data") or []
            if data:
                out = []
                for item in sorted(data, key=lambda x: x["rk"])[:top_n]:
                    sc = item["sc"]  # SH600410 / SZ000158 / BJxxxxxx
                    out.append({"rank": int(item["rk"]), "code": sc[2:],
                                "market": sc[:2]})
                return out
            last = "empty data"
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(5)
    raise RuntimeError(f"emappdata stockrank failed: {last}")


def fetch_names_prices(entries):
    """Fill name/price/prev_close from Tencent quotes (best effort)."""
    import requests
    prefixed = [("sh" if e["market"] == "SH" else
                 "bj" if e["market"] == "BJ" else "sz") + e["code"]
                for e in entries]
    r = requests.get("https://qt.gtimg.cn/q=" + ",".join(prefixed),
                     timeout=45, headers=UA)
    by_code = {}
    for chunk in r.text.strip().split(";"):
        chunk = chunk.strip()
        if "=" not in chunk:
            continue
        f = chunk.split("=", 1)[1].strip().strip('"').split("~")
        if len(f) < 6:
            continue
        try:
            by_code[f[2]] = {"name": f[1], "price": float(f[3]),
                             "prev_close": float(f[4])}
        except ValueError:
            continue
    for e in entries:
        q = by_code.get(e["code"]) or {}
        e["name"] = q.get("name", "")
        e["entry_price"] = q.get("price")
        e["prev_close"] = q.get("prev_close")
    return entries


def compute_hot_levels(code, price, today, days, bars_fn=None):
    """Original-rule levels from daily bars (no UZI panel for hot names)."""
    bars_fn = bars_fn or hc.daily_bars
    prior = hc.trading_days_before(today, days, 20)
    bars = bars_fn(code, prior[0], prior[-1]) if prior else {}
    closes = [bars[d]["close"] for d in prior if d in bars]
    highs = [bars[d]["high"] for d in prior if d in bars]
    ma10 = round(sum(closes[-10:]) / len(closes[-10:]), 2) if len(closes) >= 10 else None
    ma20 = round(sum(closes) / len(closes), 2) if len(closes) >= 20 else None
    p20h = max(highs) if highs else None
    uzi_like = {"code": code, "panel_price": price, "ma10": ma10,
                "ma20": ma20,
                "battle_plan": {"stop": round(price * 0.85, 2),
                                "target": round(price * 1.25, 2)},
                "candles_60d": [{"date": d, "high": bars[d]["high"]}
                                for d in prior if d in bars]}
    stop, stop_src, target, target_src, p20h2, _ = hc.compute_levels(
        uzi_like, today, days)
    return {"ma10": ma10, "ma20": ma20, "prior20h": p20h2,
            "stop": stop, "stop_source": stop_src,
            "target": target, "target_source": target_src}


def settle_entry(entry, today, days, bars_fn=None):
    """Settle a pending entry whose next trading day <= today.
    Returns True if settled now."""
    if entry.get("status") != "pending":
        return False
    nxt = hc.next_trading_day(entry["date"], days)
    if not nxt or nxt > today:
        return False
    bars_fn = bars_fn or hc.daily_bars
    bar = (bars_fn(entry["code"], nxt, nxt) or {}).get(nxt)
    if not bar:
        entry["settle_note"] = f"no daily bar for {nxt} yet"
        return False
    entry_px, stop, target = (entry.get("entry_price"), entry.get("stop"),
                              entry.get("target"))
    if not entry_px:
        entry["status"] = "unsettled_no_entry_price"
        return True
    if stop is not None and bar["low"] <= stop and \
            target is not None and bar["high"] >= target:
        exit_px, reason = stop, "stop_both_touched"
    elif stop is not None and bar["low"] <= stop:
        exit_px, reason = stop, "stop"
    elif target is not None and bar["high"] >= target:
        exit_px, reason = target, "target"
    else:
        exit_px, reason = bar["close"], "close"
    entry.update({
        "status": "settled", "settle_date": nxt,
        "next_open": bar["open"], "next_high": bar["high"],
        "next_low": bar["low"], "next_close": bar["close"],
        "exit_price": exit_px, "exit_reason": reason,
        "hypothetical_return_pct": round((exit_px / entry_px - 1) * 100, 2),
        "next_close_return_pct": round((bar["close"] / entry_px - 1) * 100, 2),
    })
    return True


def ledger_path():
    return os.path.join(hc.OUT_DIR, "hot_shadow_ledger.json")


def run(today, rank_fn=None, quotes_fn=None, bars_fn=None):
    days = hc.load_calendar()
    if not hc.is_trading_day(today, days):
        print(f"HOT_SHADOW NON_TRADING_DAY {today}")
        return 0
    datestr = today.replace("-", "")
    ledger = hc.load_json(ledger_path(), {"entries": []}) or {"entries": []}
    settled = sum(1 for e in ledger["entries"]
                  if settle_entry(e, today, days, bars_fn=bars_fn))

    doc = {"date": today,
           "recorded_at_cst": datetime.now(hc.CST).strftime("%Y-%m-%d %H:%M:%S"),
           "source": "Eastmoney stockrank getAllCurrentList (emappdata) "
                     "+ Tencent qt.gtimg.cn quotes",
           "rule": "record-only shadow; entry=snapshot price; stop=MA10 "
                   "(fallback MA20, then entry x0.85); target=prior20h "
                   "capped entry x1.25 floored entry x1.05; next-day "
                   "settle, both-touched=stop, else close; no fees",
           "entries": [], "fetch_error": None}
    try:
        entries = (rank_fn or fetch_rank)()
        entries = (quotes_fn or fetch_names_prices)(entries)
        for e in entries:
            e = dict(e)
            e["date"] = today
            e["status"] = "pending"
            if e.get("entry_price"):
                e.update(compute_hot_levels(e["code"], e["entry_price"],
                                            today, days, bars_fn=bars_fn))
            else:
                e["levels_error"] = "no snapshot price; levels not computed"
            doc["entries"].append(e)
    except Exception as exc:  # noqa: BLE001 - 留痕不编造
        doc["fetch_error"] = f"{type(exc).__name__}: {exc}"[:300]
        print(f"HOT_SHADOW FETCH-ERROR {today}: {doc['fetch_error']}")

    # Idempotent per day: replace today's ledger entries on re-run.
    ledger["entries"] = [e for e in ledger["entries"]
                         if e.get("date") != today] + doc["entries"]
    ledger["updated_at_cst"] = doc["recorded_at_cst"]
    hc.save_json(ledger_path(), ledger)
    hc.save_json(os.path.join(hc.OUT_DIR, f"hot_shadow_{datestr}.json"), doc)

    lines = [f"# 热点影子实验 {today}", "",
             "东财人气榜前 2 名，只记录不买入。假想买入价=记录时价"
             "（16:30 收盘后即收盘价），止损=10 日均线，目标=前 20 日"
             "最高价（上限 +25%、下限 +5%），次日按原规则结算。", ""]
    if doc["fetch_error"]:
        lines.append(f"取数失败（已留痕，未编造）：{doc['fetch_error']}")
    for e in doc["entries"]:
        lines.append(
            f"- 第{e['rank']}名 {e.get('name','')} {e['code']}.{e['market']}："
            f"记录价 {e.get('entry_price')}，止损 {e.get('stop')}"
            f"（{e.get('stop_source')}），目标 {e.get('target')}"
            f"（{e.get('target_source')}），状态 {e['status']}")
    lines += ["", f"台账 hot_shadow_ledger.json：本次结算旧条目 {settled} 条，"
                  f"累计 {len(ledger['entries'])} 条。"]
    with open(os.path.join(hc.OUT_DIR, f"hot_shadow_{datestr}.md"),
              "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"HOT_SHADOW {today}: entries={len(doc['entries'])} "
          f"settled={settled} fetch_error={doc['fetch_error']}")
    return 0


def main():
    today = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    return run(today)


if __name__ == "__main__":
    raise SystemExit(main())
