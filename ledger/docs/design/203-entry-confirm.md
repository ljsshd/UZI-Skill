# 203 成交确认端点

## 目的 / 非目标
- 目的：提供 `POST /api/v1/entries/confirm`，仅在 `confirmed=true` 时单事务写入回执、追加 `ENTRY_CONFIRMED` 事件、写 `trade_entries` 并投影 `positions`；锁定并返回交易日历计算的 `expected_exit_date` 与 `calendar_id`。
- 非目标：不接收未确认成交；不做卖出/结算状态推进；不猜测非交易日或覆盖外日期；不自动创建缺失的日历。
- 已知缺口：`positions` 只做初始 CONFIRMED 投影行，未实现同一 code 的加减仓合并/卖出平仓投影；`trade_entries` 无独立查询端点（仅确认响应/后续持仓与 dashboard 可见）。

## 接口
- `POST /api/v1/entries/confirm`（Bearer）
- 请求：`{"source","idempotency_key","code","name?","entry_date","quantity","price","confirmed"}`
  - `price` 为十进制字符串（`ledger.Money` 解析为整数分）；`quantity` 正整数；`confirmed` 必须为 true。
- 响应：
  - 201 首写：`{"status":"accepted","entry":{"id","code","name","entry_date","expected_exit_date","calendar_id","quantity","price":"18.10","amount":"5430.00","status":"CONFIRMED"}}`
  - 200 同键同内容：`{"status":"replayed","entry":{...原记录...}}`
  - 409 同键异内容：`{"error":"idempotency_conflict"}`
  - 422 `unconfirmed_entry_not_recorded`（不写任何数据）
  - 422 `invalid_entry_date`（非交易日）
  - 422 `calendar_missing`（日历覆盖外或下一交易日超覆盖，如 2028-01-03、2027-12-31）
  - 400 `amount_overflow`（`quantity * price_cents` 超 int64）；其余缺字段/非正数量/非正价格 400；JSON 非法 400。
  - 503 `database_unavailable`（无 DB 或 DB 错误）。

## 数据
- 迁移 `db/migrations/0002_entry_confirm.sql`（只追加，不改 0001）：
  - 新建 `trade_entries`：source+idempotency_key 唯一，code/name/entry_date/expected_exit_date/calendar_id/quantity/price_cents/amount_cents/status/created_at，数量与金额正数 CHECK。
  - `positions` 加列 `entry_id BIGINT REFERENCES trade_entries(id)`、`expected_exit_date DATE`、`calendar_id TEXT`。
  - `ledger_events.event_type` CHECK 重建增加 `ENTRY_CONFIRMED`（约束名 `ledger_events_event_type_check`）。
  - `settlement_gaps` 增加部分唯一索引 `uq_settlement_gaps_open (code,entry_date,expected_exit_date,received_price_date) WHERE status='OPEN'`。
  - Down 段完整回滚本迁移。
- 单事务顺序：`ingest_receipts` → `ledger_events`（ENTRY_CONFIRMED）→ `trade_entries` → `positions`（CONFIRMED，avg_cost=price，opened_date=entry_date，带 entry_id/expected_exit_date/calendar_id）。

## 校验
- `source`/`idempotency_key`/`code` 去空白必填；`confirmed` false 立即 422 且不调用后端写入。
- `entry_date` 先 `IsTradingDay`：非交易日 422 `invalid_entry_date`，覆盖报 `ErrCalendarMissing`→422 `calendar_missing`。
- `NextTradingDay` 得到 `expected_exit_date`；超覆盖 422 `calendar_missing`。
- `quantity > 0`、`price > 0`；金额乘法溢出检查返回 400 `amount_overflow`。
- 幂等哈希覆盖 source/key/code/name/entry_date/quantity/price/confirmed。

## 失败处理
- 未确认不写任何数据（fake 单测断言零调用/零回执；集成测试断言表行数为 0）。
- 非交易日/覆盖外/溢出/参数错误在调用后端前拒绝。
- 幂等冲突 409；同键同内容重放返回原记录（含 id）。
- 无 DB/DB 错误 503 `database_unavailable`；事务失败整体回滚。
- 结算错日保存缺口失败返回 503（见 103）。

## 验收
- 单测：`internal/api/server_test.go` `TestEntryConfirmValidationAndNormalFlow`（未确认 422 不写、非交易日/节假日 422、覆盖外/末日 422、溢出 400、201 字段和金额、重放 200、冲突 409、无 DB 503）。
- 集成测试（需 PG）：② 成交确认写入/重放/未确认不落库；④ 追加事件改删被拒；⑤ positions 金额字符串。
- 本机 Box 无 PG，集成测试仅编译并 skip；真实 PG 由 Muse 本地验收。

## 变更记录
- 第二批新增：0002 迁移、`POST /api/v1/entries/confirm`、store `ConfirmEntry` 单事务与幂等重放、单测与集成测试用例。
