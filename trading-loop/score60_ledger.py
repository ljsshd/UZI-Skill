#!/usr/bin/env python3
"""全样本胜率台账（2026-12-25 决策单#6第一步，Taro「沉默是批准」批准）。

前身是 2026-12-22 的 60 分以上台账；现扩到下午前 10 全部候选：
分档 >65 / 60-65 / <60，无分数单独计数。只记录不买，买入规则不变
（>65、14:53、覆盖率>=85%、最多 3 只）。三套影子/历史复现未做。

口径：假设评分日面板价买入，次日按止损/目标/收盘卖出，同日双触
按止损。毛收益 returnPct 不计费；净收益 netReturnPct 按明确标注的
费用假设扣费（见 FEE_NOTE，可复算）。次日日线本地缓存优先，腾讯
K 线兜底。无分数的没有面板价/止损/目标，不能同口径结算，只计数。

保留 2026-12-24 修复：afternoon_ 与 afternoon_mx_ 两种文件名都读、
按 (日期, 代码) 去重。真买过的票标 realBuy（影子统计里作废，见
review.py 对账；本台账保留其候选结果并另给剔除真买的分档汇总，
避免与预审/历史 60+ 台账口径断裂），流程外/破例买入标 overrideBuy。

输出（同一份数据写两处，防下游断供）：
- hidden_files/score60_ledger.json/.md（历史文件名，15:45 复盘 cron
  与看板 Space jiao-yi-fu-pan-kan-ban 仍读它；summary 保留
  all60/band6065/band65plus 旧键语义，新增 bandUnder60 等键）
- hidden_files/full_sample_ledger.json/.md（全样本正式名）
下游读者：daily-close-review cron(15:45)、看板 refreshDashboard
(16:00 + 16:40 静默同步，读 score60_ledger.json 的 summary/rows，
review 分档/相关性由 rows 推导)、test_reconcile_sandbox.py。
"""
import glob, json, math, os, statistics, urllib.request
from datetime import date as _date

HERE = os.path.dirname(os.path.abspath(__file__))
HIDDEN = os.path.expanduser(
    "~/workspace/goals/gametrader-simulated-a-share-trading/hidden_files")
CACHE = os.path.join(HERE, "backtest_cache", "daily")

# 费用口径（2026-12-25 Pi max 建议，Taro「有疑问就问 pi」）：
# 主口径 (a) 每只 100 股（科创板 688/689 开头 200 股）名义金额=
# 面板价*股数，真实费率含最低佣金：买入费 max(0.03%*金额,5元)，
# 卖出费 max(0.03%*卖出金额,5元)+0.05%印花税（hybrid_common.py
# fees_est/sell_fees_est 现行估算；密尔克卫卖出费实际 8.62 元与公式
# 吻合，买入费实际 7.40 元高于公式在 7303 元上的 5 元下限）。
# 敏感性口径 (b) 固定名义 6000 元纯比例费率（买 0.03%、卖
# 0.03%+0.05%，无最低佣金），价格中性对照，避免低价股最低佣金
# 占比高被误读为选股差异。毛收益不计费。不含滑点/跳空。
FEE_NOTE = ("费用主口径(a)：每只100股（科创板200股）名义金额=面板价*股数，"
            "买入费=max(0.03%*金额,5元)，卖出费=max(0.03%*卖出金额,5元)"
            "+0.05%印花税（hybrid_common现行估算；密尔克卫卖出费实际8.62元"
            "与公式吻合，买入费实际7.40元高于公式下限）；敏感性口径(b)："
            "固定名义6000元纯比例费率（买0.03%、卖0.08%，无最低佣金）"
            "作价格中性对照。毛收益不计费，不含滑点。")


def buy_fee(amount):
    return max(0.0003 * amount, 5.0)


def sell_fee(amount):
    return max(0.0003 * amount, 5.0) + 0.0005 * amount


def assumed_shares(code):
    return 200 if str(code).startswith(("688", "689")) else 100


def net_return_pct(code, buy_price, exit_price):
    """主口径净收益% + 费用明细。"""
    if not buy_price or exit_price is None:
        return None, None, None, None
    shares = assumed_shares(code)
    cost = buy_price * shares
    proceeds = exit_price * shares
    bf, sf = buy_fee(cost), sell_fee(proceeds)
    net = (proceeds - sf - cost - bf) / cost * 100
    return round(net, 2), round(bf, 2), round(sf, 2), round(cost, 2)


def net6000_return_pct(buy_price, exit_price):
    """敏感性口径：固定 6000 元纯比例费率，无最低佣金。"""
    if not buy_price or exit_price is None:
        return None
    proceeds = 6000.0 * exit_price / buy_price
    net = (proceeds - 0.0008 * proceeds - 6000.0 - 0.0003 * 6000.0) / 6000.0 * 100
    return round(net, 2)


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
    # Guard (2026-12-25): today's bar is intraday-incomplete before the
    # close; settling on it early would bake partial high/low/close
    # into the ledger. Only use it after 15:05 CST (15:45 review run).
    from datetime import datetime, timedelta, timezone
    now_cst = datetime.now(timezone(timedelta(hours=8)))
    if (now_cst.hour, now_cst.minute) < (15, 5):
        return None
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


def _today_incomplete(bar_date):
    from datetime import datetime, timedelta, timezone
    now_cst = datetime.now(timezone(timedelta(hours=8)))
    return (bar_date == now_cst.date().isoformat()
            and (now_cst.hour, now_cst.minute) < (15, 5))


def next_bar(code, market, date):
    """返回 (bar, source, diag)。diag 记录每个源的尝试结果，
    失败不再静默吞掉（2026-12-26 Pi 最小版：失败留痕）。"""
    diag = {"sourcesTried": []}
    cache_all = daily_rows(code, market)
    rows = [r for r in cache_all
            if r["date"] > date and not _today_incomplete(r["date"])]
    diag["sourcesTried"].append(
        {"source": "cache", "ok": bool(rows),
         "detail": (f"命中{rows[0]['date']}" if rows else
                    f"缓存无{date}之后日线（缓存最新"
                    f"{cache_all[-1]['date'] if cache_all else '空'}）")})
    if rows:
        return rows[0], "cache", diag
    tx_all = tencent_rows(code, market)
    rows = [r for r in tx_all
            if r["date"] > date and not _today_incomplete(r["date"])]
    diag["sourcesTried"].append(
        {"source": "tencent", "ok": bool(rows),
         "detail": (f"命中{rows[0]['date']}" if rows else
                    ("腾讯接口无返回/失败" if not tx_all else
                     f"腾讯无{date}之后日线（最新{tx_all[-1]['date']}）"))})
    if rows:
        return rows[0], "tencent", diag
    bar = tencent_today(code, market)
    ok = bool(bar and bar["date"] > date)
    diag["sourcesTried"].append(
        {"source": "tencent_today", "ok": ok,
         "detail": (f"命中{bar['date']}" if ok else
                    "腾讯当日行情无次日数据（未收盘/接口失败/日期不符）")})
    if ok:
        return bar, "tencent_today", diag
    diag["reason"] = "；".join(
        f"{t['source']}:{t['detail']}" for t in diag["sourcesTried"])
    return None, None, diag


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


def band_of(score):
    if score is None:
        return "unscored"
    if score > 65:
        return ">65"
    if score >= 60:
        return "60-65"
    return "<60"


def real_buys(hidden=None):
    """真买证据（与 review.py _real_buys 同源口径，去掉 levels 源：
    台账只读记录文件）。下午记录 filled buys + exits_mx 成交记录；
    挂单/废单（fill_qty=0、无成交价）不算。返回 {(date,code): source}，
    source=afternoon_trace 为流程内买入，exit_record 为流程外/破例。"""
    hidden = hidden or HIDDEN
    out = {}
    for path in sorted(glob.glob(os.path.join(hidden, "afternoon_mx_2*.json"))):
        try:
            doc = json.load(open(path))
        except Exception:
            continue
        for b in doc.get("buys", []) or []:
            if b.get("status") == "filled" and b.get("code") \
                    and (b.get("fill_qty") or 0) > 0:
                out[(doc.get("date"), b["code"])] = "afternoon_trace"
    for path in sorted(glob.glob(os.path.join(hidden, "exits_mx_2*.json"))):
        try:
            doc = json.load(open(path))
        except Exception:
            continue
        for e in doc.get("exits", []) or []:
            if e.get("status") == "filled" and e.get("code6") \
                    and e.get("buy_date") and (e.get("exit_qty") or 0) > 0:
                out.setdefault((e["buy_date"], e["code6"]), "exit_record")
    return out


def collect():
    # 2026-12-24 fix: read BOTH afternoon_YYYYMMDD.json and
    # afternoon_mx_YYYYMMDD.json, dedupe by (date, code), first wins.
    # 2026-12-25: all candidates (scored + unscored), not just >=60.
    out = []
    seen = set()
    real = real_buys()
    files = sorted(glob.glob(os.path.join(HIDDEN, "afternoon_2*.json"))
                   + glob.glob(os.path.join(HIDDEN, "afternoon_mx_2*.json")))
    # 最新评分日：该日未结算是正常待次日，更早日期未结算=真缺口待补
    all_dates = []
    for f in files:
        if "lock" in f:
            continue
        try:
            all_dates.append(json.load(open(f))["date"])
        except Exception:
            pass
    latest_date = max(all_dates) if all_dates else None
    for f in files:
        if "lock" in f:
            continue
        d = json.load(open(f))
        for s in d.get("stocks", []) or []:
            if not s.get("code"):
                continue
            key = (d["date"], s["code"])
            if key in seen:
                continue
            seen.add(key)
            score = s.get("score")
            band = band_of(score)
            bar, src, diag = (None, None, None)
            if band != "unscored" and s.get("panel_price"):
                got = next_bar(s["code"], s.get("market", ""), d["date"])
                bar, src = got[0], got[1]
                diag = got[2] if len(got) > 2 else None
                # 次日须紧邻：与评分日相差>5天视为数据缺口未结算
                if bar:
                    gap = (_date.fromisoformat(bar["date"])
                           - _date.fromisoformat(d["date"])).days
                    if gap > 5:
                        diag = {"sourcesTried": (diag or {}).get(
                                    "sourcesTried", []),
                                "reason": f"次日线{bar['date']}与评分日相差"
                                          f"{gap}天>5，疑数据缺口，不结算"}
                        bar, src = None, None
            px, why, ret = settle(s.get("panel_price"), s.get("stop"),
                                  s.get("target"), bar)
            net, bf, sf, notional = (
                net_return_pct(s["code"], s.get("panel_price"), px)
                if ret is not None else (None, None, None, None))
            net6000 = (net6000_return_pct(s.get("panel_price"), px)
                       if ret is not None else None)
            src_real = real.get(key)
            note = None
            if band == "unscored":
                note = "无分数：无面板价/止损/目标，不能同口径结算"
            elif not s.get("panel_price"):
                note = "有分数但无面板价，不能同口径结算"
            # 结算状态显式标记（2026-12-26）：settled 已结算 /
            # awaiting_next_day 最新评分日待次日（正常）/
            # gap_pending 更早日期应结未结（真缺口待补）/
            # not_settleable 无分数或无面板价
            if ret is not None:
                settle_status = "settled"
            elif band == "unscored" or not s.get("panel_price"):
                settle_status = "not_settleable"
            elif d["date"] == latest_date:
                settle_status = "awaiting_next_day"
            else:
                settle_status = "gap_pending"
            settle_gap = None
            if settle_status == "gap_pending":
                from datetime import datetime, timedelta, timezone
                settle_gap = {
                    "detectedAt": datetime.now(
                        timezone(timedelta(hours=8))).isoformat(
                            timespec="seconds"),
                    "reason": (diag or {}).get(
                        "reason", "次日日线取数失败（无诊断信息）"),
                    "sourcesTried": (diag or {}).get("sourcesTried", []),
                }
                note = (note + "；" if note else "") + \
                    f"未结算待补：{settle_gap['reason']}"
            out.append({
                "date": d["date"], "code": s["code"], "name": s.get("name"),
                "score": score, "coverage": s.get("coverage"),
                "buyPrice": s.get("panel_price"), "stop": s.get("stop"),
                "target": s.get("target"), "band": band,
                "nextDate": bar["date"] if bar else None,
                "nextOpen": bar["open"] if bar else None,
                "nextHigh": bar["high"] if bar else None,
                "nextLow": bar["low"] if bar else None,
                "nextClose": bar["close"] if bar else None,
                "exitPrice": px, "exitReason": why, "returnPct": ret,
                "netReturnPct": net, "net6000ReturnPct": net6000,
                "buyFee": bf, "sellFee": sf,
                "assumedShares": assumed_shares(s["code"]),
                "assumedNotional": notional,
                "settled": ret is not None, "dataSource": src,
                "settleStatus": settle_status, "settleGap": settle_gap,
                "realBuy": src_real is not None,
                "overrideBuy": src_real == "exit_record",
                # 真买过的票在影子统计里作废（review.py 对账），
                # 本台账保留候选结果并标注，另给剔除真买的汇总。
                "shadowVoid": src_real is not None,
                "note": note,
                "failureReason": (
                    ((s.get("decision") or {}).get("skip_reason") or "unscored")
                    if band == "unscored" else None),
            })
    return out


def _agg(rs):
    done = [r for r in rs if r["settled"]]
    wins = [r for r in done if r["returnPct"] > 0]
    net_wins = [r for r in done if (r.get("netReturnPct") or 0) > 0]
    exits = {}
    for r in done:
        exits[r["exitReason"]] = exits.get(r["exitReason"], 0) + 1
    def avg(vals):
        return round(sum(vals) / len(vals), 2) if vals else None
    def med(vals):
        return round(statistics.median(vals), 2) if vals else None
    gross = [r["returnPct"] for r in done]
    net = [r["netReturnPct"] for r in done if r.get("netReturnPct") is not None]
    net6000 = [r["net6000ReturnPct"] for r in done
               if r.get("net6000ReturnPct") is not None]
    wins_v = [v for v in gross if v > 0]
    losses_v = [v for v in gross if v <= 0]
    trimmed = None
    if len(gross) >= 10:
        k = max(1, int(len(gross) * 0.1))
        trimmed = avg(sorted(gross)[k:-k])
    top3 = sorted(gross, reverse=True)[:3]
    return {"samples": len(rs), "settled": len(done), "wins": len(wins),
            "winRate": round(len(wins) / len(done) * 100, 1) if done else None,
            "avgReturnPct": avg(gross), "medianReturnPct": med(gross),
            "netWins": len(net_wins),
            "netWinRate": round(len(net_wins) / len(done) * 100, 1) if done else None,
            "avgNetReturnPct": avg(net), "medianNetReturnPct": med(net),
            "avgNet6000ReturnPct": avg(net6000),
            "medianNet6000ReturnPct": med(net6000),
            "avgWinPct": avg(wins_v), "avgLossPct": avg(losses_v),
            "trimmedMeanPct": trimmed,
            "top3SumPct": round(sum(top3), 2) if top3 else None,
            "exitCounts": exits}


def _pearson(pairs):
    if len(pairs) < 3:
        return None
    mx = sum(p[0] for p in pairs) / len(pairs)
    my = sum(p[1] for p in pairs) / len(pairs)
    num = sum((p[0] - mx) * (p[1] - my) for p in pairs)
    den = math.sqrt(sum((p[0] - mx) ** 2 for p in pairs)
                    * sum((p[1] - my) ** 2 for p in pairs))
    return round(num / den, 2) if den else None


def _unscored(rows):
    rs = [r for r in rows if r["band"] == "unscored"]
    reasons = {}
    for r in rs:
        k = r.get("failureReason") or "unscored"
        reasons[k] = reasons.get(k, 0) + 1
    return {"samples": len(rs), "settled": 0,
            "sharePct": round(len(rs) / len(rows) * 100, 1) if rows else None,
            "reasons": reasons,
            "note": "打分失败/未评分桶：留在全样本分母，不计入分档胜负均值，"
                    "无面板价/止损/目标，不推算收益"}


def _pending(rows):
    """未结算缺口显式汇总（2026-12-26）：gap_pending=应结未结待补，
    awaiting_next_day=最新评分日待次日（正常，不算缺口）。"""
    gaps = [r for r in rows if r.get("settleStatus") == "gap_pending"]
    awaiting = [r for r in rows
                if r.get("settleStatus") == "awaiting_next_day"]
    return {
        "gapCount": len(gaps),
        "awaitingNextDayCount": len(awaiting),
        "gapRows": [{"date": r["date"], "code": r["code"],
                     "name": r["name"], "score": r["score"],
                     "band": r["band"],
                     "reason": (r.get("settleGap") or {}).get("reason"),
                     "detectedAt": (r.get("settleGap") or {}).get(
                         "detectedAt")} for r in gaps],
        "text": (f"{len(gaps)}只未结算待补" if gaps
                 else "无未结算缺口")
                + (f"；{len(awaiting)}只待次日结算（最新评分日，正常）"
                   if awaiting else ""),
    }


def log_settle_failures(rows, hidden=None):
    """失败留痕只追加日志 hidden_files/ledger_settle_failures.jsonl，
    按 (评分日,代码,发现日期) 去重，重跑幂等不重复记。返回新增条数。"""
    hidden = hidden or HIDDEN
    path = os.path.join(hidden, "ledger_settle_failures.jsonl")
    seen = set()
    if os.path.exists(path):
        for line in open(path):
            try:
                e = json.loads(line)
                seen.add((e.get("date"), e.get("code"),
                          (e.get("detectedAt") or "")[:10]))
            except Exception:
                continue
    added = 0
    with open(path, "a") as f:
        for r in rows:
            if r.get("settleStatus") != "gap_pending":
                continue
            gap = r.get("settleGap") or {}
            key = (r["date"], r["code"], (gap.get("detectedAt") or "")[:10])
            if key in seen:
                continue
            seen.add(key)
            f.write(json.dumps(
                {"date": r["date"], "code": r["code"], "name": r["name"],
                 "score": r["score"], "band": r["band"],
                 "detectedAt": gap.get("detectedAt"),
                 "reason": gap.get("reason"),
                 "sourcesTried": gap.get("sourcesTried", [])},
                ensure_ascii=False) + "\n")
            added += 1
    return added


def summarize(rows):
    scored = [r for r in rows if r["band"] != "unscored"]
    no_real = [r for r in rows if not r.get("realBuy")]
    done = [r for r in scored if r["settled"]]
    return {
        # 旧键语义不变（看板 60+ 板块/影子对照仍读）
        "all60": _agg([r for r in rows if r["band"] in ("60-65", ">65")]),
        "band6065": _agg([r for r in rows if r["band"] == "60-65"]),
        "band65plus": _agg([r for r in rows if r["band"] == ">65"]),
        # 全样本新增
        "bandUnder60": _agg([r for r in rows if r["band"] == "<60"]),
        "allScored": _agg(scored),
        "unscored": _unscored(rows),
        "composition": {
            "total": len(rows), "scored": len(scored),
            "unscored": len(rows) - len(scored),
            "text": f"{len(rows)}={len(scored)}有分+{len(rows)-len(scored)}打分失败/未评分"},
        "pendingSettlement": _pending(rows),
        "realBuys": len([r for r in rows if r.get("realBuy")]),
        "overrideBuys": len([r for r in rows if r.get("overrideBuy")]),
        "exclRealBuys": {
            "band65plus": _agg([r for r in no_real if r["band"] == ">65"]),
            "band6065": _agg([r for r in no_real if r["band"] == "60-65"]),
            "bandUnder60": _agg([r for r in no_real if r["band"] == "<60"]),
        },
        "correlation": {
            "n": len(done),
            "scoreVsGrossReturn": _pearson(
                [(r["score"], r["returnPct"]) for r in done]),
            "scoreVsNetReturn": _pearson(
                [(r["score"], r["netReturnPct"]) for r in done
                 if r.get("netReturnPct") is not None]),
        },
    }


def main():
    rows = sorted(collect(), key=lambda r: (r["date"], r["code"]))
    log_settle_failures(rows)
    data = {"note": "全样本台账（决策单#6第一步，2026-12-25批准）：下午前10"
                    "全部候选分档>65/60-65/<60，无分数单独计数；只记录不买，"
                    "买入规则不变（>65、14:53、覆盖率>=85%、最多3只）。"
                    "假设面板价买入、次日止损/目标/收盘卖出，双触按止损。"
                    + FEE_NOTE,
            "feeAssumption": FEE_NOTE,
            "summary": summarize(rows), "rows": rows}
    for name in ("score60_ledger", "full_sample_ledger"):
        with open(os.path.join(HIDDEN, name + ".json"), "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    s = data["summary"]
    lines = ["# 全样本胜率台账（只记录不买，买入规则不变）", "",
             "口径：下午前10全部候选，假设面板价买入、次日止损/目标/收盘卖出，"
             "双触按止损；无分数无面板价/止损/目标，不能同口径结算，只计数。",
             FEE_NOTE, "",
             f"样本构成：{s['composition']['text']}；打分失败/未评分桶 "
             f"{s['unscored']['samples']}只（占{s['unscored']['sharePct']}%，"
             f"原因{s['unscored']['reasons']}），留在分母、不计分档胜负、不推算收益。",
             f"未结算状态：{s['pendingSettlement']['text']}"
             + ("（" + "、".join(
                 f"{g['date']} {g['name']} {g['code']}"
                 for g in s['pendingSettlement']['gapRows']) + "）"
                if s['pendingSettlement']['gapRows'] else "")
             + "。缺口原因见各行标注与 ledger_settle_failures.jsonl。",
             "主指标看中位数+胜率；均值受极值影响（<60档尤其），旁看截尾均值/平均盈亏。",
             "置信区间/bootstrap：未提供（未实现，不编造）。", "",
             "| 分档 | 只数 | 已结算 | 胜率(毛) | 中位毛 | 平均毛(极值依赖) | 截尾均值 | 平均盈利 | 平均亏损 | 胜率(净a) | 中位净a | 平均净a | 平均净b(6000比例) | 退出构成 |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for label, key in ((">65（过买入线）", "band65plus"),
                       ("60-65（只观察）", "band6065"),
                       ("<60（不合格/仅观察，不买）", "bandUnder60"),
                       ("全部有分数", "allScored"),
                       ("60+（旧口径）", "all60")):
        a = s[key]
        lines.append(
            f"| {label} | {a['samples']} | {a['settled']} | {a['winRate']} | "
            f"{a['medianReturnPct']} | {a['avgReturnPct']} | "
            f"{a['trimmedMeanPct']} | {a['avgWinPct']} | {a['avgLossPct']} | "
            f"{a['netWinRate']} | {a['medianNetReturnPct']} | "
            f"{a['avgNetReturnPct']} | {a['avgNet6000ReturnPct']} | "
            f"{a['exitCounts']} |")
    lines.append(f"| 打分失败/未评分 | {s['unscored']['samples']} | 0 | - | - | - | - | - | - | - | - | - | - | "
                 f"原因{s['unscored']['reasons']}，不推算收益 |")
    lines += ["", f"分数与次日收益相关性：已结算{s['correlation']['n']}只，"
              f"毛{s['correlation']['scoreVsGrossReturn']}，"
              f"净{s['correlation']['scoreVsNetReturn']}。",
              f"真买{s['realBuys']}只（破例/流程外{s['overrideBuys']}只，"
              "影子统计作废、台账保留并标注；剔除真买汇总见 JSON exclRealBuys）。",
              "", "| 日期 | 股票 | 分数 | 分档 | 覆盖率 | 买入价 | 止损 | 目标 | 次日 | 卖出 | 毛收益 | 净收益a(100股) | 净收益b(6000) | 标注 |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        tags = []
        if r["overrideBuy"]:
            tags.append("破例买入")
        elif r["realBuy"]:
            tags.append("真买")
        if r["note"]:
            tags.append(r["note"])
        lines.append(
            f"| {r['date']} | {r['name']} {r['code']} | {r['score']} | "
            f"{r['band']} | {r['coverage']} | {r['buyPrice']} | {r['stop']} | "
            f"{r['target']} | {r['nextDate'] or '未结算'} | "
            f"{(str(r['exitPrice']) + ' ' + str(r['exitReason'])) if r['settled'] else '-'} | "
            f"{str(r['returnPct']) + '%' if r['settled'] else '-'} | "
            f"{str(r['netReturnPct']) + '%' if r['settled'] else '-'} | "
            f"{str(r['net6000ReturnPct']) + '%' if r['settled'] else '-'} | "
            f"{'；'.join(tags)} |")
    lines += ["", "汇总：" + json.dumps(s, ensure_ascii=False)]
    text = "\n".join(lines) + "\n"
    for name in ("score60_ledger", "full_sample_ledger"):
        with open(os.path.join(HIDDEN, name + ".md"), "w") as f:
            f.write(text)
    print(json.dumps(s, ensure_ascii=False))
    for r in rows:
        print(r["date"], r["name"], r["score"], r["band"],
              r["nextDate"], r["exitReason"], r["returnPct"],
              r["netReturnPct"])


if __name__ == "__main__":
    main()
