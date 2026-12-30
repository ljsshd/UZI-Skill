# 台账后端设计文档索引

状态说明：`已实现（单测）` 表示代码与单测在本机通过；真实 PostgreSQL 集成需设置 `TEST_DATABASE_URL` 在本地 PG 环境运行（Box 无 PG，仅编译并 skip）。

| 编号 | 标题 | 状态 | 对应代码路径 | 验收方式 |
|---|---|---|---|---|
| 101 | 事件追加与幂等 | 已实现（单测） | `internal/ledger/idempotency.go`、`internal/store/store.go`、`db/migrations/0001_init.sql`、`0002_entry_confirm.sql` | `go test ./internal/ledger ./internal/api`；集成测试①④ |
| 102 | 每日候选批次 | 已实现（单测） | `internal/ledger/candidates.go`、`internal/store/store.go`、`internal/api/server.go` | `go test ./internal/...`；集成测试① |
| 103 | 结算校验与缺口 | 已实现（单测） | `internal/settlement/settlement.go`、`internal/store/store.go`、`internal/api/server.go` | `go test ./internal/settlement ./internal/api`；集成测试③ |
| 104 | 历史台账审计与修复 | 已实现（单测/CLI） | `internal/audit/`、`internal/ingest/`、`cmd/ledgerctl/`、`internal/store/store.go` | `go test ./cmd/ledgerctl ./internal/audit ./internal/ingest`；audit CLI |
| 105 | 金额与十进制 | 已实现（单测） | `internal/ledger/money.go`、`internal/store/query.go`、`internal/api/entries.go` | `go test ./internal/ledger ./internal/api`；集成测试⑤ |
| 106 | 鉴权、健康检查与启动校验 | 已实现（单测） | `internal/api/server.go`、`internal/config/config.go`、`cmd/server/main.go` | `go test ./internal/api ./internal/config`；集成测试⑥ |
| 201 | 交易日历全量内置 | 已实现（单测） | `internal/calendar/calendar.go`、`internal/calendar/data/`、`scripts/gen_calendar.py` | `go test ./internal/calendar`；audit CLI `calendar_id` |
| 202 | 只读查询 API | 已实现（单测；真实 PG 待验收） | `internal/api/query.go`、`internal/store/query.go`、`internal/query/query.go`、`db/queries/` | `go test ./internal/api`；集成测试⑤ |
| 203 | 成交确认端点 | 已实现（单测；真实 PG 待验收） | `internal/api/entries.go`、`internal/store/entries.go`、`db/migrations/0002_entry_confirm.sql` | `go test ./internal/api`；集成测试②④⑤ |
| 204 | 集成测试与迁移校验 | 已实现（编译/skip；真实 PG 待验收） | `internal/api/integration_test.go`、`db/db.go`、`internal/store/query.go`、`cmd/server/main.go` | `go vet -tags integration ./...`、`go test -tags integration -count=1 ./...`（设 `TEST_DATABASE_URL` 时全跑） |

## 未实现或环境限制汇总

- 本机 Box 无 PostgreSQL：真实迁移与集成测试写库未实跑，仅编译通过并在无 `TEST_DATABASE_URL` 时 skip；正式库未迁移。
- Vue 只读前端未实现；查询 API 已就绪。
- `audit_runs` 目前无写入路径，`GET /api/v1/audits` 空表返回空数组。
- `positions` 仅实现成交确认初始投影，无卖出/结算状态与持仓合并更新。
- 鉴权仅为 Bearer 占位，无用户体系/密钥轮换；无自动迁移；无队列/分布式事务。
- 交易规则与 UZI Python 未修改。
