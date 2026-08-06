"""网络预检 + NetworkProfile · v2.16.0.

v2.10.2 原版只测 5 个国内 TCP connect · 无法区分"国内通 + 境外不通".

v2.13.5 升级：9 目标分 3 组 + 代理检测 + NetworkProfile dataclass.

v2.16.0 升级：
- HTTP 级探测（urllib HEAD）替代 TCP socket · GFW 在 HTTP/TLS 层拦截时不会误报
- 双路径探测：每域名测直连 + 走代理两条路，自动选最优路由
- 本地代理自动启用：检测到 Clash/V2Ray 在跑且能解锁境外域名时自动设 env
- 国内域名自动走直连（NO_PROXY 排除）· 不走代理绕路
- NetworkProfile 新增 routing 表 + proxy_port + auto_proxy_set
- 新增 domain_route() / get_proxy_url() 公开 API 供下游查询

**使用**:
    from lib.network_preflight import get_network_profile, domain_route

    prof = get_network_profile()  # 跑预检

    # 下游查询某域名该走直连还是代理
    route = domain_route("api.coingecko.com")  # → "proxy"
    proxy = get_proxy_url()                     # → "http://127.0.0.1:7897" or None
"""
from __future__ import annotations

import json
import logging
import os
import socket
import ssl
import threading
import time
import urllib.request
import urllib.error
from dataclasses import dataclass, asdict, field
from pathlib import Path

_LOGGER = logging.getLogger(__name__)
_PROXY_LOCK = threading.Lock()  # 保护 _auto_set_proxy_if_helpful 的 env 读写


@dataclass
class DomainCheck:
    domain: str
    group: str  # "domestic" | "overseas" | "search"
    reachable: bool
    latency_ms: int
    error: str = ""
    purpose: str = ""
    route: str = ""  # v2.16 · "direct" | "proxy" | "blocked"


# ───────────────────────────────────────────────────────────────
# 目标清单 · 3 组 × 3 域 = 9 目标
# ───────────────────────────────────────────────────────────────

_DOMESTIC_TARGETS = [
    ("push2.eastmoney.com", "东财 push2 · A 股行情主源"),
    ("www.cninfo.com.cn", "巨潮 cninfo · 公告/行业 PE"),
    ("stock.xueqiu.com", "雪球数据"),
]

_OVERSEAS_TARGETS = [
    ("query1.finance.yahoo.com", "Yahoo Finance · 美股数据"),
    ("api.coingecko.com", "CoinGecko · 加密市场流动性"),
    ("baike.baidu.com", "百度百科 · 公司词条（国内直连但海外代理可能反被拦）"),
]

_SEARCH_TARGETS = [
    ("duckduckgo.com", "DuckDuckGo · ddgs"),
    ("www.baidu.com", "百度搜索"),
    ("api.github.com", "GitHub API · 通用网络健康度"),
]

_ALL_TARGETS: list[tuple[str, str, str]] = (
    [(d, g, p) for (d, p) in _DOMESTIC_TARGETS for g in ["domestic"]]
    + [(d, g, p) for (d, p) in _OVERSEAS_TARGETS for g in ["overseas"]]
    + [(d, g, p) for (d, p) in _SEARCH_TARGETS for g in ["search"]]
)


# ───────────────────────────────────────────────────────────────
# NetworkProfile · 结构化输出
# ───────────────────────────────────────────────────────────────

@dataclass
class NetworkProfile:
    """v2.16.0 · 网络情况的结构化画像 · 供 agent 和 DIM_STRATEGIES 自适应."""
    domestic_ok: bool = False
    overseas_ok: bool = False
    search_ok: bool = False
    has_proxy: bool = False  # HTTP_PROXY / HTTPS_PROXY / ALL_PROXY 任一设置
    proxy_url: str = ""
    proxy_port: int = 0       # v2.16 · 本地代理端口（供下游构造 proxy URL）
    auto_proxy_set: bool = False  # v2.16 · 是否自动设了代理 env
    routing: dict = field(default_factory=dict)  # v2.16 · {domain: "direct"|"proxy"|"blocked"}
    domestic_count: int = 0   # 通的数量（0-3）
    overseas_count: int = 0
    search_count: int = 0
    avg_latency_ms: int = 0
    recommendation: str = ""  # 给 agent 看的一句话建议
    severity: str = "ok"      # ok | warning | degraded | critical
    probed_at: float = 0.0    # unix timestamp
    checks: list = field(default_factory=list)  # List[dict] (asdict(DomainCheck))
    # v2.15.2 (#30) · 更细的自检信息
    local_proxy: dict = field(default_factory=dict)  # {has_local_proxy, detected, hint}
    diagnostics: list = field(default_factory=list)  # [{group, status, affected_fetchers, fix}]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "NetworkProfile":
        d = dict(d)
        d.pop("checks", None)
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


# ───────────────────────────────────────────────────────────────
# v2.16 · HTTP 级探测（替换 TCP socket · 测真实应用层可达性）
# ───────────────────────────────────────────────────────────────

def _http_probe(domain: str, proxy: str | None = None,
                path: str = "/", timeout: float = 5.0,
                force_no_proxy: bool = False) -> tuple[bool, int, str]:
    """urllib HEAD 请求测域名 HTTP 可达性.

    Args:
        domain: 目标域名
        proxy: 代理 URL（如 "http://127.0.0.1:7897"）· None = 走默认
        path: 请求路径
        timeout: 超时秒数
        force_no_proxy: True → 强制直连（绕过 macOS 系统代理自动检测）

    Returns:
        (reachable, latency_ms, error) · error 为空字符串表示无错误.
    """
    url = f"https://{domain}{path}"
    t0 = time.time()

    try:
        ctx = ssl.create_default_context()
        if proxy:
            # 显式指定代理
            proxy_handler = urllib.request.ProxyHandler({
                "https": proxy,
                "http": proxy,
            })
            opener = urllib.request.build_opener(proxy_handler,
                                                  urllib.request.HTTPSHandler(context=ctx))
        elif force_no_proxy:
            # 强制直连 · 绕过 macOS _scproxy 系统代理自动检测
            # ProxyHandler({}) 表示所有协议不走代理
            no_proxy_handler = urllib.request.ProxyHandler({})
            opener = urllib.request.build_opener(no_proxy_handler,
                                                  urllib.request.HTTPSHandler(context=ctx))
        else:
            # 默认 · macOS 会通过 _scproxy 走系统代理（如果有）
            opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=ctx))

        req = urllib.request.Request(url, method="HEAD")
        resp = opener.open(req, timeout=timeout)
        try:
            return True, int((time.time() - t0) * 1000), ""
        finally:
            resp.close()

    except (urllib.error.URLError, urllib.error.HTTPError,
            ssl.SSLError, socket.timeout, OSError, ConnectionError) as e:
        if isinstance(e, urllib.error.HTTPError):
            return True, int((time.time() - t0) * 1000), f"HTTP {e.code}"
        err_str = str(e)[:80]
        return False, int((time.time() - t0) * 1000), err_str


# ───────────────────────────────────────────────────────────────
# v2.16 · 双路径探测 + 智能路由
# ───────────────────────────────────────────────────────────────

def _dual_probe(domain: str, proxy_url: str | None,
                timeout: float = 5.0) -> DomainCheck:
    """对单个域名探两条路径：强制直连 + 走代理，返回最优结果的 DomainCheck.

    策略：强制直连优先（绕过 macOS 系统代理）· 直连通→direct · 直连不通→试代理→proxy.
    这样能正确区分"真·直连可达"和"靠系统代理才可达"的域名.

    Args:
        domain: 目标域名
        proxy_url: 代理 URL（如 "http://127.0.0.1:7897"）· None 表示无可用代理
        timeout: 单次探测超时秒数

    Returns:
        DomainCheck · route 字段为 "direct" / "proxy" / "blocked".
    """
    route = "blocked"
    reachable = False
    latency_ms = 0
    error = ""

    # 1. 强制直连（绕过 macOS 系统代理 auto-detect）
    direct_ok, direct_ms, direct_err = _http_probe(
        domain, proxy=None, timeout=timeout, force_no_proxy=True)

    if direct_ok:
        route = "direct"
        reachable = True
        latency_ms = direct_ms
        error = direct_err if direct_err else ""
    elif proxy_url:
        # 2. 直连不通 · 走代理
        proxy_ok, proxy_ms, proxy_err = _http_probe(domain, proxy=proxy_url, timeout=timeout)
        if proxy_ok:
            route = "proxy"
            reachable = True
            latency_ms = proxy_ms
            error = f"direct blocked · proxy OK ({proxy_err if proxy_err else ''})"
        else:
            error = f"direct: {direct_err[:40]} | proxy: {proxy_err[:40]}"
    else:
        error = direct_err

    return DomainCheck(
        domain=domain, group="", reachable=reachable,
        latency_ms=latency_ms, error=error, route=route,
    )


def _build_routing_table(checks: list[DomainCheck]) -> dict[str, str]:
    """从 checks 构建路由表 · {domain: route}.

    Args:
        checks: 双路径探测结果列表

    Returns:
        {domain: "direct"|"proxy"|"blocked"} 字典.
    """
    return {c.domain: c.route for c in checks}


# ───────────────────────────────────────────────────────────────
# 代理检测
# ───────────────────────────────────────────────────────────────

def _detect_proxy() -> tuple[bool, str]:
    """从 env 检测代理配置 · 返 (has_proxy, proxy_url)."""
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
                "https_proxy", "http_proxy", "all_proxy"):
        v = os.environ.get(var, "").strip()
        if v and v.lower() not in ("off", "no", "false"):
            return True, f"{var}={v}"
    return False, ""


_LOCAL_PROXY_PORTS = [
    (7890, "Clash (HTTP)"),
    (7891, "Clash (SOCKS)"),
    (7897, "Clash Verge"),
    (10808, "V2rayN"),
    (1080, "Shadowsocks / SOCKS5 通用"),
    (8888, "Charles / Fiddler"),
]


def _detect_local_proxy() -> dict:
    """检测本机常见代理端口是否开启.

    返回 {
        "has_local_proxy": bool,
        "detected": [{"port": 7890, "name": "Clash"}, ...],
        "hint": "...",
    }
    """
    detected = []
    for port, name in _LOCAL_PROXY_PORTS:
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=0.3)
            sock.close()
            detected.append({"port": port, "name": name})
        except (socket.timeout, ConnectionRefusedError, OSError):
            continue

    has_env_proxy, _ = _detect_proxy()
    hint = ""
    if detected and not has_env_proxy:
        names = ", ".join(d["name"] for d in detected)
        hint = (
            f"检测到本地代理运行（{names}）但 env 未设 HTTPS_PROXY · "
            f"若海外源不通请：\n"
            f"   export HTTPS_PROXY=http://127.0.0.1:{detected[0]['port']} && export HTTP_PROXY=http://127.0.0.1:{detected[0]['port']}"
        )
    elif not detected and has_env_proxy:
        hint = "HTTPS_PROXY 已设但本地代理端口未响应 · 代理可能没启动 · unset 后重试"

    return {
        "has_local_proxy": bool(detected),
        "detected": detected,
        "hint": hint,
    }


# ───────────────────────────────────────────────────────────────
# v2.16 · 自动代理 env 设置
# ───────────────────────────────────────────────────────────────

def _auto_set_proxy_if_helpful(
    checks: list[DomainCheck],
    local_proxy_info: dict,
    has_env_proxy: bool,
) -> tuple[bool, int]:
    """如果检测到本地代理运行但 env 未设 · 自动设置 HTTPS_PROXY + NO_PROXY.

    策略：
    - 用户手动设了代理 env → 不覆盖（尊重已有配置）
    - 本地代理在跑但没设 env → 自动设置（确保 requests/akshare/curl 等也能走代理）
    - NO_PROXY 排除国内域名，避免逆向上墙
    - 利用 checks 验证至少一个域名经代理可达后才设 env，避免代理无效却污染全局

    Args:
        checks: 双路径探测结果（_dual_probe 输出）
        local_proxy_info: _detect_local_proxy() 返回的字典
        has_env_proxy: 用户是否已手动设置代理 env

    Returns:
        (did_set, proxy_port) · did_set=True 表示本次自动设置了 env.
    """
    if has_env_proxy:
        return False, 0  # 用户已配 · 不覆盖

    detected = local_proxy_info.get("detected", [])
    if not detected:
        return False, 0

    # 验证代理确实解锁了至少一个域名，避免端口开放但代理无效时污染全局
    proxy_unlocks = sum(1 for c in checks if c.route == "proxy")
    if proxy_unlocks == 0:
        return False, 0

    proxy_port = detected[0]["port"]
    proxy_url = f"http://127.0.0.1:{proxy_port}"

    with _PROXY_LOCK:
        os.environ["HTTPS_PROXY"] = proxy_url
        os.environ["HTTP_PROXY"] = proxy_url
        os.environ["NO_PROXY"] = (
            "push2.eastmoney.com,cninfo.com.cn,stock.xueqiu.com,"
            "baidu.com,baike.baidu.com,.eastmoney.com,.cninfo.com.cn,"
            ".xueqiu.com,.10jqka.com.cn,.sina.com.cn,.baidu.com,"
            ".gov.cn,.csrc.gov.cn,.miit.gov.cn,.ndrc.gov.cn,"
            ".hexun.com,.stockstar.com,.yuncaijing.com,"
            ".cls.cn,.yicai.com,.chinamoney.com.cn,"
            ".gtimg.cn,.wallstreetcn.com"
        )
        os.environ["no_proxy"] = os.environ["NO_PROXY"]

    return True, proxy_port


# ═══════════════════════════════════════════════════════════════
# 公开 API
# ═══════════════════════════════════════════════════════════════


def domain_route(domain: str) -> str | None:
    """查询某域名应走什么路由 · 从缓存 network_profile.json 读取.

    Args:
        domain: 目标域名

    Returns:
        "direct"  — 直连
        "proxy"   — 需走代理
        "blocked" — 直连和代理都不可达
        None      — 缓存不存在 / 域名不在探测列表中
    """
    try:
        cache_dir = Path(__file__).resolve().parent.parent / ".cache" / "_global"
        cache_file = cache_dir / "network_profile.json"
        if not cache_file.exists():
            return None
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        routing = data.get("routing", {})
        return routing.get(domain)
    except Exception as e:
        _LOGGER.debug("domain_route lookup failed for %s: %s", domain, e)
        return None


def get_proxy_url() -> str | None:
    """获取当前代理 URL（自动设置或手动配置）.

    Returns:
        代理 URL 字符串（如 "http://127.0.0.1:7897"）· 无代理时返回 None.
    """
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        v = os.environ.get(var, "").strip()
        if v and v.startswith("http"):
            return v
    try:
        cache_dir = Path(__file__).resolve().parent.parent / ".cache" / "_global"
        cache_file = cache_dir / "network_profile.json"
        if cache_file.exists():
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            pp = data.get("proxy_port", 0)
            if pp:
                return f"http://127.0.0.1:{pp}"
    except Exception as e:
        _LOGGER.debug("get_proxy_url cache lookup failed: %s", e)
    return None


def needs_proxy(domain: str) -> bool:
    """域名是否需要走代理.

    Args:
        domain: 目标域名

    Returns:
        True 表示该域名需走代理 · False 表示直连/不可达/未探测.
    """
    return domain_route(domain) == "proxy"


# ═══════════════════════════════════════════════════════════════
# 诊断 + 建议
# ═══════════════════════════════════════════════════════════════


def diagnose_source(profile: "NetworkProfile") -> list[dict]:
    """v2.15.2 (#30) · 按数据源分组给出诊断 + 修复建议."""
    diagnostics = []

    if not profile.domestic_ok:
        diagnostics.append({
            "group": "domestic",
            "status": "🔴 不通",
            "affected_fetchers": ["fetch_basic", "fetch_financials", "fetch_industry", "fetch_peers",
                                  "fetch_events", "fetch_capital_flow", "fetch_lhb", "fetch_fund_holders"],
            "affected_count": 8,
            "fix": (
                "主要问题：push2.eastmoney.com / cninfo / xueqiu 全挂 · 绝大多数 fetcher 无法工作\n"
                "  1. 检查 VPN 是否指向国内 IP（海外 VPN 会被东财反向 GFW）\n"
                "  2. 尝试：unset HTTPS_PROXY HTTP_PROXY ALL_PROXY\n"
                "  3. 如用 Clash · 检查规则是否把 *.eastmoney.com / cninfo / xueqiu.com 走 direct"
            ),
        })
    elif profile.domestic_count < 3:
        diagnostics.append({
            "group": "domestic",
            "status": "⚠ 部分不通",
            "affected_fetchers": ["受影响具体域名见 checks 明细"],
            "affected_count": 3 - profile.domestic_count,
            "fix": "多数 fetcher 仍可工作 · 查 checks 明细看具体是哪个域名不通",
        })

    if not profile.overseas_ok:
        diagnostics.append({
            "group": "overseas",
            "status": "🔴 不通",
            "affected_fetchers": ["yfinance(_kline_us_chain)", "_yahoo_v8_chart", "CoinGecko / Binance / ECB"],
            "affected_count": 3,
            "fix": (
                "Yahoo / CoinGecko 等海外源挂 · 美股 / 港股 / 加密数据会降级\n"
                "  1. 确认 VPN 能访问海外（浏览器访问 finance.yahoo.com 测试）\n"
                "  2. 中国大陆不需要海外源就能分析 A 股 · 此项可忽略\n"
                "  3. 若必须：开 Clash 全局模式 + export HTTPS_PROXY=http://127.0.0.1:7890"
            ),
        })

    if not profile.search_ok:
        diagnostics.append({
            "group": "search",
            "status": "🔴 不通",
            "affected_fetchers": ["fetch_moat", "fetch_industry(dynamic)", "fetch_policy",
                                  "fetch_sentiment(ddgs)", "fetch_trap_signals"],
            "affected_count": 5,
            "fix": (
                "DuckDuckGo / 百度搜索 全挂 · 5 个定性维度将降级\n"
                "  1. 百度搜索被挡：中国大陆一般能通 · 检查是否 DNS 污染\n"
                "  2. DDGS 被挡：走 VPN 或切百度搜索作为唯一源\n"
                "  3. 实在不通：设 UZI_SKIP_WS=1 跳过 web search 部分"
            ),
        })

    return diagnostics


def _build_recommendation(p: NetworkProfile) -> tuple[str, str]:
    """根据 profile 生成 agent-facing 建议文本 + severity."""
    proxy_unlocks = sum(1 for c in p.checks if c.get("route") == "proxy")

    if p.domestic_count >= 2 and p.overseas_count >= 2 and p.search_count >= 2:
        sev = "ok"
    elif p.domestic_count >= 2 and p.search_count >= 1:
        sev = "warning"
    elif p.domestic_count >= 1:
        sev = "degraded"
    else:
        sev = "critical"

    if p.auto_proxy_set:
        prefix = (f"🔀 已自动启用代理 127.0.0.1:{p.proxy_port} · "
                  f"{proxy_unlocks} 域名走代理 · 国内直连")
    elif p.domestic_ok and p.overseas_ok and p.search_ok:
        prefix = "✓ 全网通畅 · Playwright 可抓境内+境外所有源"
    elif p.domestic_ok and not p.overseas_ok and p.search_ok:
        prefix = (
            "✓ 国内网络正常 · ✗ 境外受限 · "
            "Playwright 只抓国内源（东财 F10 / cninfo / 雪球 public / 百度搜索）· "
            "跳过 Yahoo / CoinGecko / 英文 Wikipedia"
        )
    elif p.domestic_ok and not p.overseas_ok and not p.search_ok:
        prefix = (
            "⚠ 国内通 · 搜索受限 · 境外不通 · "
            "Playwright 只抓国内无搜索依赖的源（东财 F10 / cninfo / 雪球 page）· "
            "跳 baidu/百度搜索/Yahoo/CoinGecko"
        )
    elif not p.domestic_ok and p.overseas_ok:
        prefix = (
            "⚠ 境外 VPN 环境 · 国内源受限 · "
            "Playwright 可抓 Yahoo/CoinGecko · 但不抓东财 push2（国内限外 IP）· "
            "建议 akshare 配合用 xueqiu fallback"
        )
    elif p.domestic_count >= 1:
        prefix = "⚠ 网络不稳 · 建议 --depth lite + 跳过 Playwright 省时间"
    else:
        prefix = "🔴 网络严重不通 · 建议退出修网络 · lite 模式也会失败"

    direct_count = sum(1 for c in p.checks if c.get("route") == "direct")
    proxy_count = sum(1 for c in p.checks if c.get("route") == "proxy")
    blocked_count = sum(1 for c in p.checks if c.get("route") == "blocked")
    routing_parts = []
    if direct_count:
        routing_parts.append(f"{direct_count} 直连")
    if proxy_count:
        routing_parts.append(f"{proxy_count} 走代理")
    if blocked_count:
        routing_parts.append(f"{blocked_count} 不通")
    routing_tail = " · ".join(routing_parts) if routing_parts else ""

    rec = prefix
    if routing_tail and p.auto_proxy_set:
        rec += f"  ({routing_tail})"
    elif routing_tail:
        rec += f"  路由: {routing_tail}"
    return rec, sev


# ═══════════════════════════════════════════════════════════════
# 主入口
# ═══════════════════════════════════════════════════════════════


def run_preflight(verbose: bool = True, timeout: float = 5.0) -> NetworkProfile:
    """跑预检 · 返 NetworkProfile（v2.16 HTTP 级双路径探测）· 自动写 cache.

    v2.16 改进：
    - HTTP HEAD 探测代替 TCP socket · 不误报 GFW 层拦截
    - 双路径：直连 + 代理同时测，自动选最优路由
    - 本地代理自动启用：检测到 Clash 且能解锁域名时自动设 HTTPS_PROXY + NO_PROXY
    """
    has_env_proxy, env_proxy_url = _detect_proxy()
    local_proxy_info = _detect_local_proxy()

    # ── 确定代理 URL ──
    effective_proxy: str | None = None
    if env_proxy_url:
        effective_proxy = env_proxy_url.split("=", 1)[-1] if "=" in env_proxy_url else env_proxy_url
    elif local_proxy_info["detected"]:
        effective_proxy = f"http://127.0.0.1:{local_proxy_info['detected'][0]['port']}"

    # ── 双路径探测 ──
    results: list[DomainCheck] = []
    for domain, group, purpose in _ALL_TARGETS:
        r = _dual_probe(domain, effective_proxy, timeout=timeout)
        r.group = group
        r.purpose = purpose
        results.append(r)

    # ── v2.16 · 自动设置代理 env ──
    auto_set, proxy_port = _auto_set_proxy_if_helpful(results, local_proxy_info, has_env_proxy)

    # ── 统计 ──
    dom_ok = sum(1 for r in results if r.group == "domestic" and r.reachable)
    ovs_ok = sum(1 for r in results if r.group == "overseas" and r.reachable)
    sch_ok = sum(1 for r in results if r.group == "search" and r.reachable)

    avg_lat = 0
    reachable_latencies = [r.latency_ms for r in results if r.reachable]
    if reachable_latencies:
        avg_lat = int(sum(reachable_latencies) / len(reachable_latencies))

    prof = NetworkProfile(
        domestic_ok=dom_ok >= 2,
        overseas_ok=ovs_ok >= 2,
        search_ok=sch_ok >= 2,
        has_proxy=has_env_proxy or auto_set,
        proxy_url=env_proxy_url or (f"127.0.0.1:{proxy_port}" if auto_set else ""),
        proxy_port=proxy_port or (
            local_proxy_info["detected"][0]["port"] if local_proxy_info["detected"] else 0
        ),
        auto_proxy_set=auto_set,
        routing=_build_routing_table(results),
        domestic_count=dom_ok,
        overseas_count=ovs_ok,
        search_count=sch_ok,
        avg_latency_ms=avg_lat,
        probed_at=time.time(),
        checks=[asdict(r) for r in results],
        local_proxy=local_proxy_info,
    )
    prof.recommendation, prof.severity = _build_recommendation(prof)
    prof.diagnostics = diagnose_source(prof)

    if verbose:
        total = len(results)
        reachable_count = sum(1 for r in results if r.reachable)
        proxy_routed = sum(1 for r in results if r.route == "proxy")
        proxy_tag = ""
        if auto_set:
            proxy_tag = f" · 🔀 已自动代理 127.0.0.1:{proxy_port}"
        elif effective_proxy and proxy_routed > 0:
            proxy_tag = f" · proxy={effective_proxy}"

        print(f"\n🌐 网络预检 ({reachable_count}/{total} 通 · 均延迟 {avg_lat}ms"
              f"{proxy_tag})")

        groups = [("国内", "domestic"), ("境外", "overseas"), ("搜索", "search")]
        for label, g in groups:
            grp = [r for r in results if r.group == g]
            grp_ok = sum(1 for r in grp if r.reachable)
            print(f"  [{label} {grp_ok}/{len(grp)}]")
            for r in grp:
                route_mark = ""
                if r.route == "proxy":
                    route_mark = "🔀"
                elif r.route == "blocked":
                    route_mark = "⛔"
                elif r.route == "direct":
                    route_mark = "→"

                mark = f"{route_mark}✓ {r.latency_ms:4d}ms" if r.reachable else f"{route_mark}✗ {r.error[:35]}"
                print(f"    {mark}  {r.domain:32} · {r.purpose}")
        print(f"\n  {prof.recommendation}")

        if local_proxy_info.get("hint") and not auto_set:
            print(f"  {local_proxy_info['hint']}")
        if prof.diagnostics and any(
            diag["status"].startswith("🔴") for diag in prof.diagnostics
        ):
            print(f"\n  🔧 数据源诊断")
            for diag in prof.diagnostics:
                if diag["status"].startswith("🔴"):
                    print(f"     [{diag['group']}] {diag['status']} · 影响 {diag.get('affected_count', '?')} 个 fetcher")
                    for line in diag.get("fix", "").split("\n"):
                        print(f"       {line}")
        print()

    _write_cache(prof)
    return prof


def _write_cache(prof: NetworkProfile) -> None:
    """写 network_profile.json 缓存.

    Args:
        prof: 要持久化的 NetworkProfile 对象.
    """
    try:
        cache_dir = Path(__file__).resolve().parent.parent / ".cache" / "_global"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "network_profile.json").write_text(
            json.dumps(prof.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def get_network_profile(max_age_sec: int = 300) -> NetworkProfile:
    """读 cache · 若过期（>5min）重跑预检."""
    try:
        cache_dir = Path(__file__).resolve().parent.parent / ".cache" / "_global"
        cache_file = cache_dir / "network_profile.json"
        if cache_file.exists():
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            probed_at = data.get("probed_at", 0)
            if time.time() - probed_at < max_age_sec:
                return NetworkProfile.from_dict(data)
    except Exception:
        pass
    return run_preflight(verbose=False)


def run_preflight_legacy_dict(verbose: bool = True, timeout: float = 5.0) -> dict:
    """兼容 v2.10.2 的 dict 返回格式."""
    prof = run_preflight(verbose=verbose, timeout=timeout)
    return {
        "reachable": prof.domestic_count + prof.overseas_count + prof.search_count,
        "failures": 9 - (prof.domestic_count + prof.overseas_count + prof.search_count),
        "critical_failures": 9 - (prof.domestic_count + prof.overseas_count + prof.search_count),
        "avg_latency_ms": prof.avg_latency_ms,
        "advisory": prof.recommendation,
        "severity": prof.severity,
        "results": prof.checks,
    }


if __name__ == "__main__":
    prof = run_preflight(verbose=True)
    print(f"\n[JSON summary]\n{json.dumps(prof.to_dict(), ensure_ascii=False, indent=2)[:1200]}")
