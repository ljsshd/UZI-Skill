# 101 事件追加与幂等

## 目的 / 非目标
- 目的：`ledger_events` 只追加，纠错通过追加 `VOID_SETTLEMENT` / `CORRECTION`；所有外部写入以 `(source, idempotency_key)` 幂等，同键同内容重放、同键异内容 409。
- 非目标：不提供事件修改/删除 API；不实现消息队列或跨库分布式事务；不做事件重放投影引擎。

## 接口
- HTTP 写入入口均位于 Bearer 鉴权组 `/api/v1`：`POST /candidates/batch`、`POST /settlements/submit`、`POST /entries/confirm`。
- 幂等判定：先查 `ingest_receipts` 的 `content_hash`（或事务内 `INSERT ... ON CONFLICT DO NOTHING` 后比对）。响应：
  - 首写：201 `{"status":"accepted",...}`
  - 同键同内容：200 `{"status":"replayed",...}`
  - 同键异内容：409 `{"error":"idempotency_conflict"}`
- 领域辅助：`ledger.HashContent`（确定性 JSON sha256）、`ledger.CheckIdempotency`、`ledger.ErrIdempotencyConflict`。

## 数据
- `ledger_events`（0001）：`event_id UNIQUE`、`UNIQUE(source, idempotency_key)`、`event_type` CHECK（0002 增加 `ENTRY_CONFIRMED`）、`payload JSONB`、`content_hash`。
- `ingest_receipts`（0001）：`UNIQUE(source, idempotency_key)` + `content_hash` + `payload`。
- 追加保护触发器 `trg_ledger_events_no_update_delete` 阻止 UPDATE/DELETE（0001）。
- 纠错事件类型：`VOID_SETTLEMENT`、`CORRECTION`；修复不写猜测价格。

## 校验
- `source` 与 `idempotency_key` 去空白后必须非空。
- 内容哈希基于规范化后的请求字段（含金额 `ledger.Money` 字符串表示，无 float64）。
- 重复事件使用 `ON CONFLICT (source, idempotency_key) DO NOTHING`，不覆盖历史。

## 失败处理
- 无 DB 或存储错误：写入端点返回 503 `database_unavailable`，不假装成功。
- 冲突：409 `idempotency_conflict`。
- 数据库层 UPDATE/DELETE `ledger_events` 被触发器拒绝（集成测试 ④ 覆盖）。

## 验收
- 单测：`internal/ledger/ledger_test.go`（重放/冲突哈希）、`internal/api/server_test.go`（批次/结算/成交确认重放与冲突）。
- 集成测试（需 `TEST_DATABASE_URL`）：候选批次与成交确认同键重放不重复、异内容 409，事件表改删触发触发器错误。

## 变更记录
- 第一批：建立事件/回执表、幂等哈希、候选与结算幂等。
- 第二批：新增 `ENTRY_CONFIRMED` 事件类型与成交确认事务写入；新增集成测试覆盖触发器。未修改 `0001_init.sql`。
