"""采集看板 · v2.17 · 终端实时数据采集进度.

TTY 环境：ANSI screen-redraw 看板（分组/状态/耗时/摘要行）
CI/管道环境：降级为纯文本（每完成一个 dim 打一行）

用法:
    from .collection_dashboard import CollectionDashboard

    dash = CollectionDashboard(ttl=20)
    dash.mark_running("0_basic")
    # ... fetch ...
    dash.mark_ok("0_basic", elapsed=2.3, summary="贵州茅台 · ¥1680", quality="FULL")
    dash.mark_cached("1_financials")
    dash.mark_fail("17_sentiment", elapsed=8.0, err="timeout")
    dash.done()
"""
from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field


# ── 维度分组 + 中文标签 ──────────────────────────────────────────

_DIM_META: dict[str, tuple[str, str]] = {
    "0_basic":          ("📌 基础",    "基本信息"),
    "1_financials":     ("💰 财务",    "三表 + ROE"),
    "2_kline":          ("📈 行情",    "K线 + 均线"),
    "3_macro":          ("🌍 宏观",    "利率/汇率/周期"),
    "4_peers":          ("🏢 同业",    "对标估值"),
    "5_chain":          ("🔗 产业链",   "上下游"),
    "6_fund_holders":   ("🏦 机构",    "基金持仓"),
    "6_research":       ("📋 研报",    "券商评级"),
    "7_industry":       ("🏭 行业",    "景气度/TAM"),
    "8_materials":      ("🧱 原材料",   "成本构成"),
    "9_futures":        ("📊 期货",    "商品联动"),
    "10_valuation":     ("💎 估值",    "PE/PB 分位"),
    "11_governance":    ("⚖️ 治理",    "质押/增减持"),
    "12_capital_flow":  ("💵 资金",    "北向/主力"),
    "13_policy":        ("📜 政策",    "补贴/监管"),
    "14_moat":          ("🏰 护城河",   "竞争优势"),
    "15_events":        ("⚡ 事件",    "催化剂/风险"),
    "16_lhb":           ("🐉 龙虎榜",   "游资席位"),
    "17_sentiment":     ("💬 舆情",    "雪球/热度"),
    "18_trap":          ("🛡️ 杀猪",    "杀猪盘检测"),
    "19_contests":      ("🏆 大赛",    "实盘组合"),
}

_GROUP_ORDER = [
    "📌 基础", "💰 财务", "📈 行情", "💎 估值", "🌍 宏观",
    "🏢 同业", "🔗 产业链", "🏭 行业", "🏰 护城河", "⚖️ 治理",
    "🧱 原材料", "📊 期货", "🏦 机构", "📋 研报", "💵 资金",
    "📜 政策", "⚡ 事件", "🐉 龙虎榜", "💬 舆情", "🛡️ 杀猪", "🏆 大赛",
]


@dataclass
class _DimState:
    dim_key: str
    group: str
    label: str
    status: str = "pending"   # pending|running|ok|cached|fail
    elapsed: float = 0.0
    summary: str = ""
    quality: str = ""
    error: str = ""


def _is_tty() -> bool:
    """检测是否终端 · 非 TTY 降级为纯文本."""
    if not sys.stdout.isatty():
        return False
    # CI 常见 env 标记
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        return False
    return True


# ═══════════════════════════════════════════════════════════════

class CollectionDashboard:
    """采集进度看板 · thread-safe."""

    def __init__(self, dim_keys: list[str] | None = None):
        self._tty = _is_tty()
        self._lock = threading.Lock()
        self._start = time.time()
        self._dims: dict[str, _DimState] = {}

        keys = dim_keys or list(_DIM_META.keys())
        for k in keys:
            group, label = _DIM_META.get(k, ("📦 其他", k))
            self._dims[k] = _DimState(dim_key=k, group=group, label=label)

        self._drawn_once = False

    # ── 公开 API ──────────────────────────────────────────────

    def mark_running(self, dim_key: str):
        self._update(dim_key, "running")

    def mark_ok(self, dim_key: str, elapsed: float, summary: str = "",
                quality: str = ""):
        self._update(dim_key, "ok", elapsed, summary, quality)

    def mark_cached(self, dim_key: str):
        self._update(dim_key, "cached")

    def mark_fail(self, dim_key: str, elapsed: float, err: str = ""):
        self._update(dim_key, "fail", elapsed, "", "", err)

    def _update(self, dim_key: str, status: str, elapsed: float = 0.0,
                summary: str = "", quality: str = "", error: str = ""):
        ds = self._dims.get(dim_key)
        if not ds:
            return
        with self._lock:
            ds.status = status
            ds.elapsed = elapsed
            ds.summary = summary
            ds.quality = quality
            ds.error = error
            self._render()

    def done(self, extra_lines: list[str] | None = None):
        """打印最终汇总 · 看板不再刷新."""
        with self._lock:
            self._render(final=True, extra_lines=extra_lines or [])

    # ── 渲染 ──────────────────────────────────────────────────

    def _render(self, final: bool = False, extra_lines: list[str] | None = None):
        """TTY: ANSI 全量刷新 · 非 TTY: 增量打印."""
        if not self._tty:
            self._render_plain(final)
            return

        dims_by_group: dict[str, list[_DimState]] = {}
        for g in _GROUP_ORDER:
            dims_by_group[g] = []
        for ds in self._dims.values():
            dims_by_group.setdefault(ds.group, []).append(ds)

        total = len(self._dims)
        done = sum(1 for ds in self._dims.values() if ds.status in ("ok", "cached", "fail"))
        fail_n = sum(1 for ds in self._dims.values() if ds.status == "fail")
        ok_n = sum(1 for ds in self._dims.values() if ds.status == "ok")
        cached_n = sum(1 for ds in self._dims.values() if ds.status == "cached")
        elapsed = time.time() - self._start

        bar_w = 30
        filled = int(done / total * bar_w) if total else 0
        bar = "█" * filled + "░" * (bar_w - filled)
        pct = done * 100 // total if total else 0

        STATUS_ICON = {"ok": "✅", "cached": "📦", "fail": "❌",
                       "running": "⏳", "pending": "⬜"}

        lines: list[str] = []
        lines.append(f"\033[2J\033[H📊 采集看板  [{bar}] {done}/{total} ({pct}%)"
                     f"  ⏱ {elapsed:.0f}s")

        # 分组渲染
        for group in _GROUP_ORDER:
            dims = dims_by_group.get(group, [])
            if not dims:
                continue
            lines.append(f"\n  {group}")
            for ds in dims:
                icon = STATUS_ICON.get(ds.status, "⬜")
                elapsed_str = f" {ds.elapsed:4.1f}s" if ds.elapsed > 0 else "   ..."
                extra = ""
                if ds.status == "ok":
                    extra = ds.summary[:40] if ds.summary else ds.quality
                elif ds.status == "cached":
                    extra = "(缓存)"
                elif ds.status == "fail":
                    extra = ds.error[:40] if ds.error else "失败"
                elif ds.status == "running":
                    extra = "采集..."
                lines.append(f"    {icon} {ds.dim_key:18s} {elapsed_str}  {extra}")

        if final:
            lines.append(f"\n  ──────────────────────────────")
            lines.append(f"  {done}/{total} 完成 · ✅{ok_n} 📦{cached_n} ❌{fail_n}"
                         f"  ⏱ {elapsed:.1f}s")
            for el in (extra_lines or []):
                lines.append(f"  {el}")
        else:
            lines.append(f"\n  {' ' * 60}")  # 占位避免闪烁

        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()
        self._drawn_once = True

    def _render_plain(self, final: bool):
        """非 TTY 降级 · 每完成一个只打一行."""
        # 只在 final 时打印汇总表 · 过程不打（避免刷屏）
        if not final:
            return

        dims_by_group: dict[str, list[_DimState]] = {}
        for g in _GROUP_ORDER:
            dims_by_group[g] = []
        for ds in self._dims.values():
            dims_by_group.setdefault(ds.group, []).append(ds)

        total = len(self._dims)
        ok_n = sum(1 for ds in self._dims.values() if ds.status == "ok")
        cached_n = sum(1 for ds in self._dims.values() if ds.status == "cached")
        fail_n = sum(1 for ds in self._dims.values() if ds.status == "fail")
        elapsed = time.time() - self._start

        STATUS_ICON = {"ok": "✅", "cached": "📦", "fail": "❌",
                       "running": "…", "pending": "⬜"}

        print(f"\n📊 采集完成 ({total} 维 · {elapsed:.1f}s)")
        for group in _GROUP_ORDER:
            dims = dims_by_group.get(group, [])
            if not dims:
                continue
            print(f"  {group}")
            for ds in dims:
                icon = STATUS_ICON.get(ds.status, "⬜")
                extra = ""
                if ds.status == "ok":
                    extra = ds.summary[:40] if ds.summary else ds.quality
                elif ds.status == "cached":
                    extra = "(缓存)"
                elif ds.status == "fail":
                    extra = ds.error[:40] if ds.error else "失败"
                t = f" {ds.elapsed:5.1f}s" if ds.elapsed else "      -"
                print(f"    {icon} {ds.dim_key:18s}{t}  {extra}")
        print(f"  ✅{ok_n} 📦{cached_n} ❌{fail_n}  ⏱ {elapsed:.1f}s\n")
