---
name: network-preflight
description: 网络连通性预检工具。当用户要求"测一下网络"、"网络预检"、"连通性测试"、"代理通不通"、"检查网络环境"、"域名能不能连"、"帮我测一下连通性"、"preflight"、"network check"、"network diagnostic"时使用。检测国内/境外/搜索三组域名连通性，自动识别本地代理并给出路由建议。
version: 1.0.0
author: FloatFu-true
license: MIT
metadata:
  hermes:
    tags: [network, connectivity, proxy, preflight, diagnostics, infrastructure]
    related_skills: [deep-analysis]
---

# Network Preflight · 网络连通性预检

## 触发场景

- 用户说"测一下网络"、"检查连通性"、"网络预检"、"代理通不通"、"域名能不能访问"
- 深度分析前自动触发：跑 `deep-analysis` 前先测网络，避免 22 个 fetcher 逐个超时
- `/preflight` 或 `/network-check` 命令

## 执行方式

### 首选 · Python 预检模块（功能最全 · 自动代理）

直接调用项目已有的 `skills/deep-analysis/scripts/lib/network_preflight.py`：

```bash
cd skills/deep-analysis/scripts && python3 -c "
import sys; sys.path.insert(0, '.')
from lib.network_preflight import run_preflight
prof = run_preflight()
"
```

这个模块会：
- 用 HTTP HEAD 请求测试 9 个关键域名的真实可达性（不是 TCP socket）
- 双路径探测：强制直连 + 走代理，自动选最优路由
- 检测本地代理端口（Clash 7890/7897、V2Ray 10808 等）
- **自动设置** `HTTPS_PROXY` + `NO_PROXY`（国内域名直连、境外走代理）
- 输出 `NetworkProfile`：severity / routing table / 诊断建议
- 缓存结果到 `.cache/_global/network_profile.json`

agent 跑完后读取关键字段向用户汇报：

```python
prof = run_preflight(verbose=False)
print(f"severity: {prof.severity}")
print(f"domestic: {prof.domestic_ok}  overseas: {prof.overseas_ok}  search: {prof.search_ok}")
print(f"auto_proxy_set: {prof.auto_proxy_set}")
print(f"routing: {prof.routing}")
```

### 备选 · curl 探测（Python 环境不可用时）

```bash
# 国内组
curl -sS --max-time 5 -o /dev/null -w "push2.eastmoney.com: HTTP %{http_code}\n" https://push2.eastmoney.com/api/qt/stock/get
curl -sS --max-time 5 -o /dev/null -w "cninfo.com.cn: HTTP %{http_code}\n" https://www.cninfo.com.cn/
curl -sS --max-time 5 -o /dev/null -w "stock.xueqiu.com: HTTP %{http_code}\n" https://stock.xueqiu.com/

# 境外组
curl -sS --max-time 5 -o /dev/null -w "query1.finance.yahoo.com: HTTP %{http_code}\n" https://query1.finance.yahoo.com/
curl -sS --max-time 5 -o /dev/null -w "api.coingecko.com: HTTP %{http_code}\n" https://api.coingecko.com/
curl -sS --max-time 5 -o /dev/null -w "baike.baidu.com: HTTP %{http_code}\n" https://baike.baidu.com/

# 搜索组
curl -sS --max-time 5 -o /dev/null -w "duckduckgo.com: HTTP %{http_code}\n" https://duckduckgo.com/
curl -sS --max-time 5 -o /dev/null -w "baidu.com: HTTP %{http_code}\n" https://www.baidu.com/
curl -sS --max-time 5 -o /dev/null -w "api.github.com: HTTP %{http_code}\n" https://api.github.com/
```

## 检测目标 · 3 组 × 3 域 = 9 目标

| 组 | 域名 | 用途 |
|---|---|---|
| 国内 | `push2.eastmoney.com` | 东财行情主源 |
| 国内 | `www.cninfo.com.cn` | 巨潮公告/行业 PE |
| 国内 | `stock.xueqiu.com` | 雪球数据 |
| 境外 | `query1.finance.yahoo.com` | Yahoo Finance · 美股 |
| 境外 | `api.coingecko.com` | CoinGecko · 加密 |
| 境外 | `baike.baidu.com` | 百度百科 |
| 搜索 | `duckduckgo.com` | DuckDuckGo |
| 搜索 | `www.baidu.com` | 百度搜索 |
| 搜索 | `api.github.com` | GitHub API |

## 结果解读

Python 预检模块输出示例：

```
🌐 网络预检 (9/9 通 · 均延迟 818ms · 🔀 已自动代理 127.0.0.1:7890)
  [国内 3/3]
    →✓  265ms  push2.eastmoney.com
    →✓  204ms  www.cninfo.com.cn
    →✓  253ms  stock.xueqiu.com
  [境外 3/3]
    →✓ 4534ms  query1.finance.yahoo.com
    🔀✓  781ms  api.coingecko.com               ← 走代理
    →✓  159ms  baike.baidu.com
  [搜索 3/3]
    🔀✓  748ms  duckduckgo.com                   ← 走代理
    →✓  114ms  www.baidu.com
    →✓  307ms  api.github.com

  🔀 已自动启用代理 127.0.0.1:7890 · 2 域名走代理 · 国内直连
```

- `→` = 直连通
- `🔀` = 直连被墙，走代理通
- `⛔` = 直连和代理都不通

### Severity 评级

| 评级 | 条件 | 对 deep-analysis 影响 |
|---|---|---|
| ok | 国内 ≥2 + 境外 ≥2 + 搜索 ≥2 | 可正常跑 full depth |
| warning | 国内 ≥2 + 搜索 ≥1 | 境外源不通 · 美股港股降级 |
| degraded | 国内 ≥1 | 建议 --depth lite |
| critical | 全不通 | 不建议跑 · 先修网络 |

### 代理诊断

| 症状 | 可能根因 | 处理 |
|---|---|---|
| 国内源全不通 | VPN 指向境外 · 东财反向封禁 | `unset HTTPS_PROXY HTTP_PROXY` |
| 境外源全不通 | 直连被 GFW 拦截 | 开 Clash/V2Ray · 模块自动设 env |
| 部分境外不通 | 代理规则不完整 | 检查 Clash 规则 |
