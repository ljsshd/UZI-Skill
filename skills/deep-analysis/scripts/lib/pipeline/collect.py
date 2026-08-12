"""pipeline.collect · wave-based 数据采集编排器.

v3.0.0 Phase 7+ · 性能跟 legacy collect_raw_data 完全对齐.

设计：
- wave 1: 0_basic 先跑（后续 fetcher 依赖 industry）
- wave 2: 非依赖型 fetcher **并发 max_workers=6** + mini_racer 串行锁（跟 legacy 一致）
- wave 3: 依赖型 fetcher（3_macro / 7_industry / 9_futures / 13_policy）
- 所有结果返 dict[dim_key, DimResult]

**业务零区别保证**：
- 输出 raw_data.json 跟 legacy 格式完全一致（ticker/data/source/fallback 顶层字段）
- pipeline-extra 元信息放 `_pipeline` 命名空间 · 下游读不到就忽略
- 性能：并发 + 锁 · 跟 legacy 对齐（cold ~5min · warm ~15s）

feature flag：UZI_PIPELINE=1 时 stage1 走新管道 · 否则走老 collect_raw_data
"""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from .fetchers.registry import FETCHER_REGISTRY, get_fetcher
from .schema import DimResult, Quality
from .collection_dashboard import CollectionDashboard


# 依赖 0_basic.industry 的 dim · 必须在 wave 3
DEPENDENT_DIMS = {"3_macro", "7_industry", "9_futures", "13_policy"}

# v3.0.0 · mini_racer V8 isolate 非 thread-safe · 这些 legacy fetcher 用 mini_racer
# 必须串行跑 · 跟 legacy `_MINI_RACER_FETCHERS` 一致
_MINI_RACER_LEGACY_MODULES = {"fetch_industry", "fetch_capital_flow", "fetch_valuation"}
_MINI_RACER_LOCK = threading.Lock()


def is_pipeline_enabled() -> bool:
    """feature flag · 默认关 · 只在 UZI_PIPELINE=1 时启用新管道."""
    return os.environ.get("UZI_PIPELINE") == "1"


def collect(ticker: Any, raw_previous: dict | None = None, max_workers: int = 6) -> dict[str, dict]:
    """主入口 · 返老格式 dict · 兼容 run_real_test 下游消费.

    raw_previous · 用于 resume 模式 · 已有缓存的 dim 跳过.

    max_workers=6 默认 · 跟 legacy 一致 · mini_racer fetcher 用 _MINI_RACER_LOCK 串行.

    返回 dict 格式（100% 跟 legacy raw_data.json 兼容）：
    {
        "0_basic": {
            "data": {...},
            "source": "...",
            "fallback": bool,                  # ← legacy 格式
            "_pipeline": {quality, data_gaps, ...}  # ← v3 pipeline 额外
        },
        ...
        "fund_managers": [...]  # top_level 溢出字段（legacy 已有此惯例）
    }
    """
    t0 = time.time()
    out: dict[str, Any] = {}
    raw_previous = raw_previous or {}

    # v2.17 · 采集看板
    dash = CollectionDashboard(dim_keys=list(FETCHER_REGISTRY.keys()))

    # Wave 1 · 0_basic 必须先跑
    dash.mark_running("0_basic")
    basic_dim = raw_previous.get("dimensions", {}).get("0_basic")
    if basic_dim and _is_resume_valid(basic_dim):
        dash.mark_cached("0_basic")
        print("  [pipeline] 0_basic · resume cache")
        out["0_basic"] = basic_dim
    else:
        print("  [pipeline] wave 1 · 0_basic", end="", flush=True)
        t_w1 = time.time()
        basic_fetcher = get_fetcher("0_basic")
        result = basic_fetcher.fetch(ticker)
        out["0_basic"] = result.to_dict()
        # 写顶层溢出字段
        for k, v in result.top_level_fields.items():
            out[k] = v
        elapsed = time.time() - t_w1
        dash.mark_ok("0_basic", elapsed,
                     _extract_summary(result, "0_basic"),
                     result.quality.value)
    basic_data = out["0_basic"].get("data") or {}

    # Wave 2 · 非依赖型 fetcher 并发
    non_dep_dims = [d for d in FETCHER_REGISTRY.keys()
                    if d not in DEPENDENT_DIMS and d != "0_basic"]
    print(f"  [pipeline] wave 2 · {len(non_dep_dims)} fetcher (max_workers={max_workers})")

    def _run(dim_key: str) -> tuple[str, dict, dict, float, str, str]:
        # 返回增加 elapsed, quality, summary
        # 检查 resume
        dash.mark_running(dim_key)
        t_dim = time.time()
        cached = raw_previous.get("dimensions", {}).get(dim_key)
        if cached and _is_resume_valid(cached):
            dash.mark_cached(dim_key)
            return dim_key, cached, {}, 0.0, "cached", ""
        fetcher = get_fetcher(dim_key)
        if not fetcher:
            dash.mark_fail(dim_key, 0.0, "未注册")
            return dim_key, DimResult.empty(dim_key).to_dict(), {}, 0.0, "missing", ""
        # v3.0.0 · mini_racer fetcher 必须串行（V8 isolate 非 thread-safe · 跟 legacy 一致）
        legacy_mod = getattr(fetcher, "_legacy_module", "")
        if legacy_mod in _MINI_RACER_LEGACY_MODULES:
            if os.environ.get("UZI_DISABLE_MINI_RACER") == "1":
                dash.mark_fail(dim_key, 0.0, "mini_racer disabled")
                return dim_key, DimResult.empty(dim_key).to_dict(), {}, 0.0, "skipped", ""
            with _MINI_RACER_LOCK:
                result = fetcher.fetch(ticker)
        else:
            result = fetcher.fetch(ticker)
        elapsed = time.time() - t_dim
        summary = _extract_summary(result, dim_key)
        return dim_key, result.to_dict(), result.top_level_fields, elapsed, result.quality.value, summary

    # 构造 raw dict 给 args_fn 用（部分 fetcher 需要从 0_basic 拿 industry）
    # 但 wave 2 的 non-dependent 不需要 raw · 此处简化
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_run, d): d for d in non_dep_dims}
        for f in as_completed(futures):
            try:
                dim_key, result_dict, top_level, elapsed, quality, summary = f.result(timeout=120)
                out[dim_key] = result_dict
                for k, v in top_level.items():
                    out[k] = v
                if quality == "cached":
                    pass  # already marked in _run
                else:
                    dash.mark_ok(dim_key, elapsed, summary, quality)
            except Exception as e:
                d = futures[f]
                dash.mark_fail(d, 0.0, str(e)[:40])
                out[d] = DimResult.error_result(d, f"{type(e).__name__}: {e}").to_dict()

    # Wave 3 · 依赖 industry 的 fetcher · 串行（industry 是 shared context）
    print(f"  [pipeline] wave 3 · {len(DEPENDENT_DIMS)} dependent fetcher")
    # 构造 raw-shaped dict 给 args_fn
    raw_for_deps = {"0_basic": out["0_basic"]}
    for dim_key in sorted(DEPENDENT_DIMS):
        dash.mark_running(dim_key)
        cached = raw_previous.get("dimensions", {}).get(dim_key)
        if cached and _is_resume_valid(cached):
            out[dim_key] = cached
            dash.mark_cached(dim_key)
            continue
        fetcher = get_fetcher(dim_key)
        if not fetcher:
            dash.mark_fail(dim_key, 0.0, "未注册")
            continue
        t_dim = time.time()
        try:
            result = _fetch_with_context(fetcher, ticker, raw_for_deps)
            out[dim_key] = result.to_dict()
            for k, v in result.top_level_fields.items():
                out[k] = v
            elapsed = time.time() - t_dim
            dash.mark_ok(dim_key, elapsed,
                         _extract_summary(result, dim_key),
                         result.quality.value)
        except Exception as e:
            dash.mark_fail(dim_key, time.time() - t_dim, str(e)[:40])
            out[dim_key] = DimResult.error_result(dim_key, f"{type(e).__name__}: {e}").to_dict()

    print()  # 留空行给看板
    dash.done()
    return out


def _extract_summary(result: DimResult, dim_key: str) -> str:
    """从 DimResult 提取关键摘要 · 采集看板用."""
    d = result.data or {}
    # 只有 ok 且 data 非空才提取
    if result.quality.value in ("missing", "error"):
        return ""

    extractors = {
        "0_basic": lambda: (
            f"{d.get('name', '?')} · ¥{d.get('price', '?')}"
            if d.get("name") else ""
        ),
        "1_financials": lambda: (
            f"ROE {d.get('roe', '?')}%" if d.get("roe") else ""
        ),
        "2_kline": lambda: (
            f"{len(d.get('kline_daily', []))}日" if d.get("kline_daily") else ""
        ),
        "3_macro": lambda: d.get("rate_cycle", "") or d.get("growth_momentum", ""),
        "4_peers": lambda: (
            f"{len(d.get('peer_table', []))}家对标" if d.get("peer_table") else ""
        ),
        "6_research": lambda: (
            f"{d.get('coverage', '')}家覆盖" if d.get("coverage") else ""
        ),
        "10_valuation": lambda: (
            f"PE {d.get('pe', '?')}" if d.get("pe") else ""
        ),
        "12_capital_flow": lambda: d.get("northbound", "") or "",
        "14_moat": lambda: str(d.get("scores", "")) if d.get("scores") else "",
        "16_lhb": lambda: (
            f"{d.get('lhb_count_30d', '')}次上榜" if d.get("lhb_count_30d") else ""
        ),
        "17_sentiment": lambda: d.get("sentiment_label", "") or "",
        "18_trap": lambda: (
            f"风险 {d.get('risk_score', '?')}" if d.get("risk_score") else ""
        ),
    }
    if dim_key in extractors:
        try:
            return str(extractors[dim_key]() or "")[:40]
        except Exception:
            return ""
    # 通用：取第一个非空 str 字段
    for k, v in d.items():
        if isinstance(v, str) and v.strip():
            return v.strip()[:40]
    return ""


def _is_resume_valid(dim_dict: dict) -> bool:
    """判断 dim cache 是否有效 · 兼容 legacy 和 v3 格式."""
    if not isinstance(dim_dict, dict):
        return False
    data = dim_dict.get("data") or {}
    # v3 格式：_pipeline.quality 不是 missing/error
    pp = dim_dict.get("_pipeline") or {}
    q = pp.get("quality") or dim_dict.get("quality", "")
    if q in ("missing", "error"):
        return False
    # legacy 格式：fallback=True 表示抓失败
    if dim_dict.get("fallback") is True:
        return False
    return bool(data)


def _fetch_with_context(fetcher, ticker, raw_context: dict) -> DimResult:
    """跑依赖型 fetcher · 把 raw_context 传给 _fetch_raw（通过 args_fn）."""
    # 临时方案：直接手动调 args_fn · bypass BaseFetcher.fetch 的 signature
    import importlib
    import time as _time
    t0 = _time.time()
    try:
        mod = importlib.import_module(fetcher._legacy_module)
        args = fetcher._args_fn(ticker, raw_context)
        result = mod.main(*args)
        if isinstance(result, dict) and "data" in result and isinstance(result["data"], dict):
            raw_data = result["data"]
        elif isinstance(result, dict):
            raw_data = result
        else:
            raw_data = {}
    except Exception as e:
        return DimResult.error_result(
            fetcher.spec.dim_key,
            error=f"{type(e).__name__}: {str(e)[:100]}",
            source=f"legacy:{fetcher._legacy_module}",
        )

    # 规约 + 校验（复用 BaseFetcher 逻辑）
    from .validators import normalize_data, validate_result
    normalized = normalize_data(raw_data, keep_zero_fields=fetcher.keep_zero_fields)
    top_level = fetcher.extract_top_level(normalized)
    dim_result = DimResult(
        dim_key=fetcher.spec.dim_key,
        data={k: v for k, v in normalized.items() if k not in top_level},
        source=f"legacy:{fetcher._legacy_module}",
        top_level_fields=top_level,
        latency_ms=int((_time.time() - t0) * 1000),
    )
    return validate_result(dim_result, fetcher.spec)
