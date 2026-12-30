# UZI 薄客户端与本地 Outbox 设计

- 状态：实施中
- 日期：2026-12-30
- 文件：`trading-loop/ledger_client.py`、`trading-loop/test_ledger_client_sandbox.py`

## 目的

为 UZI 侧提供零第三方依赖（Python 标准库）的「先落盘、后投递」薄客户端：业务主流程只把待上报数据写入本地 SQLite outbox，绝不因网络问题被阻断；独立 worker 按幂等键可靠投递到 ledger HTTP API，并按结果分类重试或终止。

> **重要边界**：
> - 本客户端**尚未接入任何实盘脚本**（如 afternoon_hybrid 等，本仓库也没有实盘脚本）。
> - 接入实盘流程**待双跑（并行跑批）批准**后再进行。
> - `entry_confirm` 使用的 `POST /api/v1/entries/confirm` **后端端点已实现**，当前入队/投递按约定契约先行实现。

## 接口

### 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LEDGER_API_URL` | 无 | 例 `http://127.0.0.1:18080` |
| `LEDGER_API_TOKEN` | 无 | Bearer token |
| `LEDGER_OUTBOX_PATH` | 模块同目录 `ledger_outbox.sqlite3` | outbox SQLite 路径（支持 `~` 展开） |
| `LEDGER_SOURCE` | `uzi` | payload 中 `source` 默认值 |

### 入队函数（只写本地 DB，绝不发 HTTP）

- `enqueue_candidates(candidates, *, source=None, idempotency_key=None, outbox_path=None) -> str`
  - payload：`POST /api/v1/candidates/batch`，body 为 `{source, idempotency_key, candidates}`。
- `enqueue_settlement(settlement: dict, *, source=None, idempotency_key=None, outbox_path=None) -> str`
  - payload：`POST /api/v1/settlements/submit`，body 为 `{source, idempotency_key, **settlement}`。
  - 字段参考：`code, entry_date, expected_exit_date?, price_date, exit_price(十进制字符串), exit_reason?, trade_status?`。
- `enqueue_entry_confirm(entry: dict, *, source=None, idempotency_key=None, outbox_path=None) -> str`
  - payload：`POST /api/v1/entries/confirm`（**后端已实现**），body 为 `{source, idempotency_key, **entry}`。
  - 字段参考：`code, entry_date, shares, buy_price(字符串), name?, stop?, target?, confirm_id?`。
- 入队失败（如目录不可写、DB 错误、同键异内容）直接抛异常，由调用方留痕；入队过程不发起网络请求。
- 金额字段（如 `buy_price`、`exit_price`）不做 `float` 转换，原样透传字符串。

### 幂等键

- 未显式提供时，按 `kind + source + 规范化 payload` 的 SHA-256 确定性生成：`sha256(canonical_json({"kind":kind,"source":source,"payload":payload_without_key}))`；同内容必得同键。
- 显式 `idempotency_key`（或 settlement / entry dict 内嵌的 `idempotency_key`）优先使用。
- 同键同内容重复入队：返回原键，不新增行。
- 同键异内容：抛 `ValueError`。

### Worker

- `run_worker_once(*, opener=None, now=None, timeout=5, jitter=None) -> dict`：返回统计
  `{processed, sent, terminal, blocked, retried, skipped_unconfigured}`。
- CLI：
  - `python3 ledger_client.py worker --once [--timeout N]`
  - `python3 ledger_client.py worker --loop --interval N`
  - `python3 ledger_client.py status`（输出 outbox 路径、是否已配置、各状态计数、到期 pending 数、blocked 明细 JSON）
- 发送：`urllib.request`，禁用代理（`ProxyHandler({})`）与重定向（自定义 handler 不跟随）；请求头 `Authorization: Bearer`、`Idempotency-Key`、`Content-Type: application/json`。
- 处理顺序：按 `created_at ASC, id ASC` 处理 `state='pending'` 且 `next_attempt_at <= now` 的到期行；单条失败不阻塞其他条。

## 数据

SQLite outbox（`WAL` + `synchronous=FULL`，`busy_timeout`）：

表 `outbox`：

| 字段 | 说明 |
| --- | --- |
| `id` | 自增主键 |
| `kind` | `candidates` / `settlement` / `entry_confirm` |
| `idempotency_key` | 唯一键 |
| `endpoint` | 目标路径 |
| `payload_json` | 规范化 JSON（含 `source` 与 `idempotency_key`） |
| `payload_hash` | `payload_json` 的 SHA-256 |
| `state` | `pending` / `sent` / `terminal` / `blocked` |
| `attempts` | 已尝试次数 |
| `next_attempt_at` | 下次到期时间 |
| `last_status` | 最近 HTTP 状态码 |
| `last_error` | 最近错误摘要（截断至 1000 字符） |
| `receipt_json` | 2xx 响应体（非 JSON 时包装 `{status, body}`） |
| `created_at` / `updated_at` | 入库 / 更新时间 |

**时间约定**：所有时间统一使用 **epoch float（秒）**，包括 `created_at`、`updated_at`、`next_attempt_at`。

结果分类：

- 2xx：`state='sent'`，保存 `receipt_json`。
- 401 / 403：`state='blocked'`（暂停，不自动重试，`status` 可见）。
- 408 / 429 / 5xx：保持 `pending`，按退避设置 `next_attempt_at`。
- 其他 4xx（含 422 日期不一致、409 冲突、400）：`state='terminal'`，留痕不重试。
- 网络错误 / 超时：保持 `pending`，退避重试。
- 未配置 `LEDGER_API_URL` 或 `LEDGER_API_TOKEN`：入队仍可；worker 跳过发送，`skipped_unconfigured` 记为当前 pending 数，并把跳过原因写入 pending 行 `last_error` 且记日志；**不**把 pending 改成 terminal。

退避：指数退避 2s 起、上限 300s；抖动为可注入点（`jitter` 参数，默认基于 `key:attempts:delay` 的 SHA-256 确定性抖动 `[0, 0.2*delay]`，可测试复现）；429（及 503）若有 `Retry-After`（秒或 HTTP-date）则优先采用。

## 校验

- `python3 trading-loop/test_ledger_client_sandbox.py`（标准库 unittest，临时目录 + 注入假 opener，**禁止真实网络**）覆盖：
  - 入队落盘、WAL/synchronous 等 pragma、确定性幂等键；
  - 同键同内容不重复、同键异内容抛 `ValueError`；
  - 2xx -> sent；422 / 409 -> terminal 且不再重试；401 -> blocked；
  - 网络失败退避（`next_attempt_at` 推后、未到期不重发、到期重发成功）；
  - 未配置时入队可 + worker 跳过留痕；
  - candidates / settlement / entry_confirm 三种 payload 形态与 source 覆盖；
  - 指数退避上限、抖动注入、429 `Retry-After`；
  - 单条失败不阻塞其他条及按序处理。
- 验收：`python3 trading-loop/test_ledger_client_sandbox.py` 退出码 0。

## 非目标

- 不引入第三方依赖（无 requests / aiohttp 等）。
- 不回填历史数据、不做跨机器 outbox 同步。
- 不自动处理 `blocked` / `terminal` 的重放（人工确认后修正环境或清库）。
- 不接入实盘脚本；接入待双跑批准。
- 不实现后端 `POST /api/v1/entries/confirm`（后端已实现，本客户端按契约先行入队/投递）。
- 不存储任何真实 token / 凭据。

## 失败处理

- 入队异常向上抛出，由调用方决定记录或补偿；入队不做任何网络尝试，避免主流程被网络阻断。
- 单条记录发送异常被捕获并只更新该行，循环继续处理后续记录。
- 未配置环境变量不消费 pending，只打标记与日志，待配置后继续投递。
- 4xx 永久性错误转 `terminal` 保留 `last_status` / `last_error` 便于排查；认证失败转 `blocked` 防止持续误投；可重试错误退避且幂等键不变，服务端可由幂等键去重。
- 响应体非 JSON 时仍保存 receipt 文本（包装 JSON），不因解析失败丢弃成功结果。
- SQLite 连接使用 `busy_timeout` 与事务提交，并发入队竞争触发唯一约束时重新比对内容，同内容返回原键、异内容抛错。

## 变更记录

- 2026-12-30（实施中）：新增标准库薄客户端、本地 SQLite outbox、确定性幂等键、退避与结果分类 worker、CLI（worker --once/--loop、status）及沙盒单测。
- 2026-12-31 验收修正：对齐后端真实 DTO（dashboard 扁平字段、positions opened_date/quantity/avg_cost、audits file_sha256/calendar_id/report、列表 {items,count}）；entry_confirm 契约 {code,name,entry_date,quantity,price,confirmed:true}，未确认入队即拒。
