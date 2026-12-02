"""Unified web search wrapper with caching + fallback chain.

Primary: ddgs (DuckDuckGo) — free, no key, works in China via proxy
Fallback: MX 妙想（/query 护城河 + /news-search 新闻）when ddgs returns
nothing (v2.15.2 · ddgs 在本机已死，见 _mx_news_search / _mx_query_snippets)

All searches go through lib/cache.py so repeated queries are cheap (12h TTL).
"""
from __future__ import annotations

import os
import time
from typing import Callable, Optional

from .cache import cached, TTL_HOURLY

try:
    from ddgs import DDGS  # type: ignore
    _DDGS_OK = True
except ImportError:
    _DDGS_OK = False

try:
    from lib.mx_api import MXClient as _MXClient
    _MX_OK = True
except ImportError:
    _MXClient = None
    _MX_OK = False


_SEARCH_TTL = 12 * 60 * 60  # 12h — news can update but we don't need bleeding edge


# ═══════════════════════════════════════════════════════════════
# v2.10.1 · 全局 ddgs 预算（防止首次跑爆炸 + Codex token 消耗过大）
# ═══════════════════════════════════════════════════════════════
# UZI_LITE=1 时 search() 进入严格预算模式：全生命周期最多 N 次真实搜索
# （命中 cache 的不计）。超出后直接返空，agent 会看到空结果知道走备选。
import threading as _threading
_BUDGET_LOCK = _threading.Lock()
_BUDGET_STATE = {"used": 0, "skipped": 0}


def _budget_allows() -> bool:
    import os
    cap_raw = os.environ.get("UZI_DDG_BUDGET")
    if not cap_raw:
        return True  # 未设预算 = 无限
    try:
        cap = int(cap_raw)
    except ValueError:
        return True
    with _BUDGET_LOCK:
        return _BUDGET_STATE["used"] < cap


def _budget_mark_used(n: int = 1) -> None:
    with _BUDGET_LOCK:
        _BUDGET_STATE["used"] += n


def _budget_mark_skipped(n: int = 1) -> None:
    with _BUDGET_LOCK:
        _BUDGET_STATE["skipped"] += n


def get_budget_state() -> dict:
    """让 fetcher 和 self_review 能查用量."""
    with _BUDGET_LOCK:
        return dict(_BUDGET_STATE)


# ═══════════════════════════════════════════════════════════════
# v2.7.3 · Trusted authority domains per dimension
# ═══════════════════════════════════════════════════════════════
# 把 Codex 建议的权威媒体 + 官方宏观源映射到定性维度。fetcher 可以调
# search_trusted(dim_key=..., query=...) 自动 prepend `(site:d1 OR site:d2 ...)`，
# 让 ddgs 限定在权威域里，显著提升结果质量（减少小红书/爬虫站噪声）。
#
# 验证（v2.7.3 发布前）：每个域 ddgs site: 查询都能返真实新闻标题。
TRUSTED_DOMAINS_BY_DIM: dict[str, tuple[str, ...]] = {
    # 宏观 / 政策
    "3_macro":  ("stats.gov.cn", "pbc.gov.cn", "safe.gov.cn", "gov.cn",
                 "chinamoney.com.cn", "chinabond.com.cn",
                 "cs.com.cn", "cnstock.com", "stcn.com", "nbd.com.cn"),
    "13_policy": ("gov.cn", "csrc.gov.cn", "miit.gov.cn", "ndrc.gov.cn",
                  "samr.gov.cn", "pbc.gov.cn", "safe.gov.cn",
                  "cs.com.cn", "cnstock.com", "stcn.com"),
    # 事件 / 公告 / 新闻
    "15_events": ("cs.com.cn", "cnstock.com", "stcn.com", "nbd.com.cn",
                  "sse.com.cn", "szse.cn", "hkexnews.hk",
                  "yicai.com", "cls.cn", "wallstreetcn.com"),
    # 舆情 / 散户
    "17_sentiment": ("xueqiu.com", "guba.eastmoney.com", "tgb.cn",
                     "jisilu.cn", "zhihu.com",
                     "nbd.com.cn", "stcn.com"),
    # 杀猪盘 / 风险信号
    "18_trap": ("zhihu.com", "weibo.com", "xiaohongshu.com", "douyin.com",
                "tgb.cn", "guba.eastmoney.com",
                "cs.com.cn", "nbd.com.cn"),
    # 行业 / 产业链
    "7_industry": ("stats.gov.cn", "miit.gov.cn", "ndrc.gov.cn",
                   "cs.com.cn", "cnstock.com", "stcn.com", "nbd.com.cn"),
    # 护城河 / 竞争格局
    "14_moat": ("nbd.com.cn", "yicai.com", "cs.com.cn", "stcn.com",
                "wallstreetcn.com", "cls.cn"),
    # 原材料 / 期货
    "8_materials": ("shfe.com.cn", "dce.com.cn", "czce.com.cn",
                    "ine.cn", "100ppi.com", "fx678.com"),
    "9_futures":   ("shfe.com.cn", "dce.com.cn", "czce.com.cn",
                    "ine.cn", "fx678.com"),
}


def trusted_domains_for(dim_key: str) -> tuple[str, ...]:
    """Return authority-ranked domains for a dim. Empty tuple if dim unknown."""
    return TRUSTED_DOMAINS_BY_DIM.get(dim_key, ())


def _ddg_search(query: str, max_results: int = 10, region: str = "cn-zh") -> list[dict]:
    """v2.10.2 · 加硬超时保护（代理/GFW 挂时卡 60s+ 的核心原因）."""
    if not _DDGS_OK:
        return []
    # 用独立线程 + 硬超时把 DDGS 内部无 timeout 的 requests 兜住
    # UZI_DDG_TIMEOUT 可调（默认 10 秒）
    import os, concurrent.futures as _cf
    timeout_sec = int(os.environ.get("UZI_DDG_TIMEOUT", "10"))

    def _inner():
        with DDGS() as d:
            return list(d.text(
                query, region=region, safesearch="off", max_results=max_results,
            ))
    try:
        with _cf.ThreadPoolExecutor(max_workers=1) as pool:
            try:
                results = pool.submit(_inner).result(timeout=timeout_sec)
            except _cf.TimeoutError:
                return [{"error": f"ddgs: timeout > {timeout_sec}s（代理/网络不通？）"}]
        # Normalize fields
        return [
            {
                "title": r.get("title", ""),
                "body": r.get("body", "") or r.get("snippet", ""),
                "url": r.get("href", "") or r.get("url", ""),
                "source": "ddgs",
            }
            for r in results
        ]
    except Exception as e:
        return [{"error": f"ddgs: {type(e).__name__}: {str(e)[:120]}"}]


# ═══════════════════════════════════════════════════════════════
# v2.15.2 · 妙想 MX 兜底（ddgs 在本机已死 · 用户 2026-12-02 批准）
# ═══════════════════════════════════════════════════════════════
# ddgs 在本机修不通：库之前漏装（已补装 ddgs 9.16.1）；装好后它的 primp
# 客户端不走系统代理，直连 DNS 失败；DuckDuckGo 对本机出口 IP 返回 202
# 机器人验证页；ddgs 9.16.1 里 bing/google/yandex 引擎被上游禁用。
# search() / search_trusted() 保持 ddgs 优先（别的机器上 ddgs 能用时
# 行为不变），只有 ddgs 返回空或全是 error 时才走 MX 兜底：
#   14_moat → MX /query（每只票只问 1 条合并问题）
#   其余（17_sentiment / 18_trap / 15_events / 3_macro / 8_materials /
#   13_policy autofill）→ MX /news-search（资讯搜索 skill，独立 150/天）
# 额度保护：news-search 每日上限默认 60 次，/query enrichment 每日上限
# 默认 20 次（估值/基础数据优先，额度用完 enrichment 跳过）；计数 + 调用
# 日志存在 .cache/_global/mx_fallback_usage.json（只记次数与 query，不记
# 业务数据）。MXClient 自带 30 分钟文件缓存，同一 query 30 分钟内只产生
# 一次真实调用；用量文件按 query 记最近一次调用时间，30 分钟内重复
# query 不重复计费。
import fcntl as _fcntl
import json as _json
import re as _re
from datetime import date as _date

_MX_CACHE_WINDOW_SEC = 30 * 60  # 与 MXClient 缓存 TTL 对齐


def _mx_news_cap() -> int:
    try:
        return int(os.environ.get("UZI_MX_NEWS_DAILY_CAP", "60"))
    except ValueError:
        return 60


def _mx_query_enrich_cap() -> int:
    try:
        return int(os.environ.get("UZI_MX_QUERY_ENRICH_DAILY_CAP", "20"))
    except ValueError:
        return 20


def _mx_usage_path():
    from pathlib import Path
    override = os.environ.get("UZI_MX_USAGE_FILE")
    if override:
        return Path(override)
    return Path(".cache/_global/mx_fallback_usage.json")


def _mx_today() -> str:
    """用量按北京时间日期切分（容器时钟是 UTC，直接用 date.today() 会在
    每天 00:00–08:00 CST 错一天）。"""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    except Exception:
        return _date.today().isoformat()


def _mx_usage_fresh() -> dict:
    return {
        "date": _mx_today(),
        "news": {"count": 0, "queries": {}},
        "query_enrich": {"count": 0, "queries": {}},
        "log": [],
    }


def _mx_usage_load() -> dict:
    path = _mx_usage_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = _json.load(f)
        if isinstance(data, dict) and data.get("date") == _mx_today():
            data.setdefault("news", {"count": 0, "queries": {}})
            data.setdefault("query_enrich", {"count": 0, "queries": {}})
            data.setdefault("log", [])
            return data
    except Exception:
        pass
    return _mx_usage_fresh()


def _mx_usage_save(data: dict) -> None:
    path = _mx_usage_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            _json.dump(data, f, ensure_ascii=False)
        tmp.replace(path)
    except Exception:
        pass


def _mx_usage_allows(skill: str, query: str) -> tuple[bool, bool]:
    """是否允许一次 MX 调用。(allowed, 是否已在 30 分钟窗口内计过费）"""
    import time as _time
    cap = _mx_news_cap() if skill == "news" else _mx_query_enrich_cap()
    now = _time.time()
    data = _mx_usage_load()
    bucket = data.get(skill) or {"count": 0, "queries": {}}
    last = (bucket.get("queries") or {}).get(query)
    if last is not None and now - float(last) < _MX_CACHE_WINDOW_SEC:
        return True, True
    if int(bucket.get("count", 0)) >= cap:
        return False, False
    return True, False


def _mx_usage_record(skill: str, query: str, n_items: int) -> None:
    """成功调用后记费（30 分钟窗口内同一 query 只记一次）。写失败不阻塞采集。"""
    import time as _time
    now = _time.time()
    path = _mx_usage_path()
    lock_path = path.with_suffix(".lock")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "w", encoding="utf-8") as lock_f:
            _fcntl.flock(lock_f.fileno(), _fcntl.LOCK_EX)
            data = _mx_usage_load()
            data.setdefault(skill, {"count": 0, "queries": {}})
            bucket = data[skill]
            last = (bucket.get("queries") or {}).get(query)
            if last is not None and now - float(last) < _MX_CACHE_WINDOW_SEC:
                return
            bucket["count"] = int(bucket.get("count", 0)) + 1
            bucket.setdefault("queries", {})[query] = now
            bucket["queries"] = {
                q: ts for q, ts in bucket["queries"].items()
                if now - float(ts) < 24 * 3600
            }
            log = data.setdefault("log", [])
            log.append({
                "ts": _time.strftime("%H:%M:%S", _time.localtime(now)),
                "skill": skill, "query": query[:80], "items": n_items,
            })
            data["log"] = log[-100:]
            _mx_usage_save(data)
    except Exception:
        pass


def get_mx_fallback_usage() -> dict:
    """让 fetcher / review 能查 MX 兜底用量."""
    return _mx_usage_load()


def _mx_memo_path():
    from pathlib import Path
    override = os.environ.get("UZI_MX_USAGE_FILE")
    if override:
        return Path(override).with_suffix(".memo.json")
    return Path(".cache/_global/mx_fallback_memo.json")


def _mx_memo_get(skill: str, query: str):
    """30 分钟内同一 (skill, query) 的已解析结果；命中则不再调 MXClient。

    让去重不依赖 MXClient 的文件缓存——STOCK_NO_CACHE=1 会绕过它，
    没有这层 memo，护城河 5 个子查询 / 舆情 6 个平台查询会各发一次
    真实调用，额度统计也会失真。
    """
    import time as _time
    path = _mx_memo_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = _json.load(f)
        entry = (data.get("queries") or {}).get(f"{skill}\n{query}")
        if entry and _time.time() - float(entry.get("ts", 0)) < _MX_CACHE_WINDOW_SEC:
            items = entry.get("items") or []
            if items:
                return list(items)
    except Exception:
        pass
    return None


def _mx_memo_put(skill: str, query: str, items: list) -> None:
    """写 memo（失败不阻塞采集）。"""
    import time as _time
    path = _mx_memo_path()
    lock_path = path.with_suffix(".lock")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "w", encoding="utf-8") as lock_f:
            _fcntl.flock(lock_f.fileno(), _fcntl.LOCK_EX)
            try:
                with open(path, encoding="utf-8") as f:
                    data = _json.load(f)
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
            now = _time.time()
            queries = data.setdefault("queries", {})
            queries[f"{skill}\n{query}"] = {"ts": now, "items": items}
            data["queries"] = {k: v for k, v in queries.items()
                               if now - float(v.get("ts", 0)) < _MX_CACHE_WINDOW_SEC}
            tmp = path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                _json.dump(data, f, ensure_ascii=False)
            tmp.replace(path)
    except Exception:
        pass


# ── query 归一化 ──────────────────────────────────────────────

_SITE_CLAUSE_RE = _re.compile(r"^\s*\((?:site:[^)]+)\)\s*")
_SITE_TOKEN_RE = _re.compile(r"site:[^\s\)]+")
_PLATFORM_PREFIXES = ("知乎", "微博", "小红书", "大V", "股吧", "雪球", "抖音", "快手", "B站")
_GENERIC_FIRST_TOKENS = {
    "中国", "行业", "国家", "政策", "利率", "宏观", "市场", "最新", "公告",
    "事件", "业绩", "合同", "监管", "补贴", "税收", "大宗", "商品", "期货",
    "原材料", "成本", "增速", "规模", "渗透率", "上下游", "套保", "货币政策",
    "降息", "汇率", "地缘",
}


def _strip_search_operators(query: str) -> str:
    """去掉 ddgs 的 site: 限定（MX 不认这种语法）。"""
    q = _SITE_CLAUSE_RE.sub("", query or "")
    q = _SITE_TOKEN_RE.sub("", q)
    return _re.sub(r"\s+", " ", q).strip()


def _extract_stock_name(query: str) -> str:
    """从搜索 query 里抽股票名（护城河/舆情/杀猪盘/事件查询都以名字开头）。

    抽不到返回 ""（如宏观通用查询 "2026 中国 利率 ..."）。
    """
    q = _strip_search_operators(query)
    for w in _PLATFORM_PREFIXES:
        if q.startswith(w):
            q = q[len(w):].strip()
            break
    if not q:
        return ""
    tok = q.split(" ")[0].replace("上市公司", "")
    if tok in _GENERIC_FIRST_TOKENS:
        return ""
    if not 2 <= len(tok) <= 6:
        return ""
    if not tok.replace("·", "").isalpha():
        return ""
    return tok


def _mx_news_query(query: str) -> str:
    """news-search 归一化：同只票的多个平台/信号查询合并成 1 条，省额度。"""
    name = _extract_stock_name(query)
    if name:
        return f"{name} 最新消息"
    return _strip_search_operators(query)


def _mx_moat_question(query: str) -> str:
    """护城河合并问题：每只票只问 1 条（MXClient 30 分钟缓存去重）。"""
    name = _extract_stock_name(query)
    if name:
        return f"{name} 护城河 核心竞争力 品牌壁垒 专利 市场份额 客户粘性 研发投入"
    return _strip_search_operators(query)


# ── MX 响应解析 ─────────────────────────────────────────────

def _parse_mx_news(result: dict) -> list[dict]:
    """news-search 响应 → {title, body, url, source: mx_news, date, authority}."""
    if not isinstance(result, dict) or result.get("error"):
        return []
    data = result.get("data") or {}
    inner = data.get("data") or {}
    sr = inner.get("llmSearchResponse") or {}
    items = sr.get("data") or []
    if not isinstance(items, list):
        items = []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        body = (it.get("content") or it.get("body") or it.get("summary") or "").strip()
        if not title and not body:
            continue
        out.append({
            "title": title,
            "body": body,
            "url": it.get("url") or "",
            "source": "mx_news",
            "date": it.get("date") or "",
            "authority": it.get("authorityLevel") or "",
        })
    return out


def _parse_mx_query_snippets(result: dict, max_snippets: int = 3) -> list[dict]:
    """MX /query 响应 → {title, body, url: "", source: mx_query}。

    取 dataTableDTOList 每个 dto 的 title + table 文本（用 nameMap 给数值
    字段加标签，如“发明专利个数：31”）；公司亮点 dto 的 company_highlight /
    company_base_info 是护城河主内容。
    """
    if not isinstance(result, dict) or result.get("error"):
        return []
    data = result.get("data") or {}
    inner = data.get("data") or {}
    sr = inner.get("searchDataResultDTO") or {}
    dtos = sr.get("dataTableDTOList") or []
    out = []
    for dto in dtos:
        if not isinstance(dto, dict):
            continue
        title = (dto.get("title") or dto.get("entityName") or "").strip()
        table = dto.get("table") or {}
        name_map = dto.get("nameMap") or {}
        if isinstance(name_map, list):
            name_map = {str(i): v for i, v in enumerate(name_map)}
        parts = []
        if isinstance(table, dict):
            for key, values in table.items():
                if key == "headName":
                    continue
                label = name_map.get(key) or name_map.get(str(key)) or ""
                if isinstance(values, list):
                    vals = [str(v).strip() for v in values
                            if str(v).strip() and str(v).strip() != "-"]
                    if not vals:
                        continue
                    seen: list[str] = []
                    for v in vals:
                        if v not in seen:
                            seen.append(v)
                    text = " / ".join(seen)
                elif isinstance(values, str) and values.strip():
                    text = values.strip()
                else:
                    continue
                parts.append(f"{label}：{text}" if label else text)
        body = " ".join(parts)
        if not title and not body:
            continue
        out.append({
            "title": title[:100],
            "body": body[:600],
            "url": "",
            "source": "mx_query",
        })
        if len(out) >= max_snippets:
            break
    return out


# ── MX 兜底入口 ─────────────────────────────────────────────

def _mx_news_search(query: str, max_results: int = 10) -> list[dict]:
    """MX /news-search 兜底（资讯搜索 skill）。失败返回 [{"error": ...}]。"""
    if not _MX_OK or _MXClient is None:
        return [{"error": "mx_news: lib.mx_api 不可用"}]
    nq = _mx_news_query(query)
    if not nq:
        return [{"error": "mx_news: 空查询"}]
    memo = _mx_memo_get("news", nq)
    if memo is not None:
        return memo[:max_results]
    allows, _already = _mx_usage_allows("news", nq)
    if not allows:
        return [{"error": f"mx_news: 今日额度已用完（上限 {_mx_news_cap()} 次）"}]
    try:
        client = _MXClient()
        if not client.available:
            return [{"error": "mx_news: MX_APIKEY 未设置"}]
        result = client.news_search(nq)
    except Exception as e:
        return [{"error": f"mx_news: {type(e).__name__}: {str(e)[:120]}"}]
    items = _parse_mx_news(result)
    if not items:
        return [{"error": "mx_news: 未返回新闻"}]
    _mx_usage_record("news", nq, len(items))
    _mx_memo_put("news", nq, items)
    return items[:max_results]


def _mx_query_snippets(query: str, max_results: int = 3) -> list[dict]:
    """MX /query 兜底（金融数据 skill，enrichment 用）。护城河每只票只问 1 条合并问题。"""
    if not _MX_OK or _MXClient is None:
        return [{"error": "mx_query: lib.mx_api 不可用"}]
    mq = _mx_moat_question(query)
    if not mq:
        return [{"error": "mx_query: 空查询"}]
    memo = _mx_memo_get("query_enrich", mq)
    if memo is not None:
        return memo[:max_results]
    allows, _already = _mx_usage_allows("query_enrich", mq)
    if not allows:
        return [{"error": f"mx_query: 今日 enrichment 额度已用完（上限 {_mx_query_enrich_cap()} 次）"}]
    try:
        client = _MXClient()
        if not client.available:
            return [{"error": "mx_query: MX_APIKEY 未设置"}]
        result = client.query(mq)
    except Exception as e:
        return [{"error": f"mx_query: {type(e).__name__}: {str(e)[:120]}"}]
    items = _parse_mx_query_snippets(result, max_snippets=max_results)
    if not items:
        return [{"error": "mx_query: 未返回内容"}]
    _mx_usage_record("query_enrich", mq, len(items))
    _mx_memo_put("query_enrich", mq, items)
    return items


# Garbage patterns — dictionary/wikipedia pages about Chinese characters, not stock data
_GARBAGE_PATTERNS = [
    "拼音", "汉语", "通用规范汉字", "常用字", "甲骨文", "部首",
    "笔画", "Unicode", "字形演变", "偏旁",
    "百科词条概述", "释义", "本义", "引申义",
]


def _is_garbage_result(r: dict) -> bool:
    """Detect dictionary/wikipedia noise — these are not stock analysis."""
    text = (r.get("body", "") + " " + r.get("title", ""))
    return sum(1 for p in _GARBAGE_PATTERNS if p in text) >= 2


def search(query: str, max_results: int = 10, cache_key_prefix: str = "ws",
           dim_key: str | None = None) -> list[dict]:
    """Perform a cached web search. Returns list of {title, body, url, source}.

    Includes a quality filter to remove dictionary/Wikipedia garbage results
    that match Chinese character definitions instead of stock analysis.

    v2.10.1 · 命中 cache 的不占预算；未命中 cache 时检查 UZI_DDG_BUDGET 预算。
    v2.15.2 · ddgs 返回空/全 error 时走 MX 兜底（dim_key="14_moat" 走 /query，
    其余走 /news-search）；ddgs 正常时行为不变。兜底结果同样进 12h 缓存。
    """
    key = f"{cache_key_prefix}__{query[:100]}__n{max_results}"

    # 先检查 cache 是否命中 —— 命中不占预算
    from lib.cache import cached, TTL_HOURLY  # re-import for scope
    # 自定义：先看 cache 有没有，没 cache 时查预算
    def _fetcher():
        if not _budget_allows():
            _budget_mark_skipped()
            return [{"_budget_exceeded": True,
                     "body": "全局 ddgs 预算已用尽（UZI_DDG_BUDGET），agent 请用 cached / hardcoded 数据"}]
        _budget_mark_used()
        ddgs_results = _ddg_search(query, max_results=max_results)
        usable = [r for r in ddgs_results
                  if "error" not in r and (r.get("title") or r.get("body"))]
        if usable:
            return ddgs_results
        # ddgs 空 / 全 error → MX 兜底（护城河走 /query，其余走 /news-search）
        if dim_key == "14_moat":
            mx_results = _mx_query_snippets(query, max_results=max_results)
        else:
            mx_results = _mx_news_search(query, max_results=max_results)
        mx_usable = [r for r in mx_results
                     if "error" not in r and (r.get("title") or r.get("body"))]
        if mx_usable:
            return mx_results
        return ddgs_results

    raw = cached("_global", key, _fetcher, ttl=_SEARCH_TTL)
    return [r for r in raw if not _is_garbage_result(r) and not r.get("_budget_exceeded")]


def search_trusted(
    query: str,
    dim_key: str,
    max_results: int = 8,
    extra_sites: tuple[str, ...] = (),
    max_sites: int = 6,
) -> list[dict]:
    """v2.7.3 · site: 限定在 dim 对应的权威域里搜索。

    把 query 与 `(site:d1 OR site:d2 ...)` 组合发给 ddgs，返回结果只来自权威
    媒体 / 官方网站。大幅减少百科/词典/小红书广告噪声，显著提升定性维度质量。

    示例：
        search_trusted("贵州茅台 2026 Q1 业绩", dim_key="15_events")
        → 只从 cs.com.cn / cnstock.com / stcn.com / nbd.com.cn / ... 返结果

    参数：
      query: 用户查询
      dim_key: 维度 key（"3_macro" / "15_events" / ...）决定 site: 白名单
      max_results: 总条数上限
      extra_sites: 追加域（比如特定行业要加自建站点）
      max_sites: OR 里最多拼几个域（过多会超过搜索引擎 query 长度）

    返回：与 search() 一致的 list[dict]。若 dim 无映射，回退到普通 search。
    """
    domains = trusted_domains_for(dim_key)
    if extra_sites:
        domains = tuple(list(domains) + list(extra_sites))
    if not domains:
        return search(query, max_results=max_results, dim_key=dim_key)
    # 截断到 max_sites
    domains = domains[:max_sites]
    site_clause = " OR ".join(f"site:{d}" for d in domains)
    combined = f"({site_clause}) {query}"
    # 独立 cache_key_prefix，避免和普通 search 撞 cache
    # dim_key 透传给 search()：ddgs 失效时 MX 兜底按维分流（14_moat 走 /query）
    return search(combined, max_results=max_results, cache_key_prefix=f"wst_{dim_key}",
                  dim_key=dim_key)


def search_multi(queries: list[str], per_query: int = 5) -> dict[str, list[dict]]:
    """Run multiple queries, return {query: results}."""
    out = {}
    for q in queries:
        out[q] = search(q, max_results=per_query)
    return out


def extract_snippets(results: list[dict], max_snippets: int = 3, body_chars: int = 200) -> list[str]:
    """Flatten results into displayable snippets for report cards."""
    snippets = []
    for r in results[:max_snippets]:
        if "error" in r:
            continue
        title = r.get("title", "")[:80]
        body = r.get("body", "")[:body_chars]
        url = r.get("url", "")
        if title or body:
            snippets.append(f"{title} · {body} · {url}")
    return snippets


def quick_summary(query: str, max_snippets: int = 3) -> dict:
    """One-shot helper: search + return title/body snippets + urls."""
    results = search(query, max_results=max_snippets * 2)
    valid = [r for r in results if "error" not in r]
    return {
        "query": query,
        "count": len(valid),
        "snippets": [
            {
                "title": r.get("title", "")[:100],
                "body": r.get("body", "")[:280],
                "url": r.get("url", ""),
            }
            for r in valid[:max_snippets]
        ],
        "has_data": len(valid) > 0,
    }


if __name__ == "__main__":
    import json
    import sys
    q = sys.argv[1] if len(sys.argv) > 1 else "贵州茅台 白酒 行业分析"
    print(json.dumps(quick_summary(q), ensure_ascii=False, indent=2))
