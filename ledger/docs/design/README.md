# 台账程序设计文档索引

状态说明：第二批已在 Muse VM 真实 PostgreSQL 16.4 实跑验收（迁移 v2、集成测试、常驻 readyz），2026-12-30。

| 编号 | 标题 | 状态 | 对应代码路径 | 验收方式 |
|---|---|---|---|---|
| 101 | 事件追加与幂等 | 已实现（单测） | `internal/ledger/idempotency.go`、`internal/store/store.go`、`db/migrations/0001_init.sql`、`0002_entry_confirm.sql` | `go test ./internal/ledger ./internal/api`；集成测试①④ |
| 102 | 每日候选批次 | 已实现（单测） | `internal/ledger/candidates.go`、`internal/store/store.go`、`internal/api/server.go` | `go test ./internal/...`；集成测试① |
| 103 | 结算校验与缺口 | 已实现（单测） | `internal/settlement/settlement.go`、`internal/store/store.go`、`internal/api/server.go` | `go test ./internal/settlement ./internal/api`；集成测试③ |
| 104 | 历史台账审计与修复 | 已实现（单测/CLI） | `internal/audit/`、`internal/ingest/`、`cmd/ledgerctl/`、`internal/store/store.go` | `go test ./cmd/ledgerctl ./internal/audit ./internal/ingest`；audit CLI |
| 105 | 金额与十进制 | 已实现（单测） | `internal/ledger/money.go`、`internal/store/query.go`、`internal/api/entries.go` | `go test ./internal/ledger ./internal/api`；集成测试⑤ |
| 106 | 鉴权、健康检查与启动校验 | 已实现（单测） | `internal/api/server.go`、`internal/config/config.go`、`cmd/server/main.go` | `go test ./internal/api ./internal/config`；集成测试⑥ |
| 201 | 交易日历全量内置 | 已实现（单测） | `internal/calendar/calendar.go`、`internal/calendar/data/`、`scripts/gen_calendar.py` | `go test ./internal/calendar`；audit CLI `calendar_id` |
| 202 | 只读查询 API | 已实现（真实 PG 验收） | `internal/api/query.go`、`internal/store/query.go`、`internal/query/query.go`、`db/queries/` | `go test ./internal/api`；集成测试⑤ |
| 203 | 成交确认端点 | 已实现（真实 PG 验收） | `internal/api/entries.go`、`internal/store/entries.go`、`db/migrations/0002_entry_confirm.sql` | `go test ./internal/api`；集成测试②④⑤ |
| 204 | 集成测试与迁移校验 | 已实现（真实 PG 验收） | `internal/api/integration_test.go`、`db/db.go`、`internal/store/query.go`、`cmd/server/main.go` | `go vet -tags integration ./...`、`go test -tags integration -count=1 ./...`（设 `TEST_DATABASE_URL` 时全跑） |
| 205 | Vue3 只读前端与 Go 托管 | 已实现（构建验收） | `web/`、`internal/webui/` | `cd web && npm run build`；`go test ./internal/webui` |
| 206 | UZI 薄客户端与 SQLite outbox | 已实现（沙盒测试，未接实盘） | `../trading-loop/ledger_client.py` | `python3 ../trading-loop/test_ledger_client_sandbox.py` |
| 207 | 常驻部署与备份 | 已实现（systemd 实机） | `deploy/` | `systemctl is-active ledger-postgres ledger-server`；curl readyz；pg_dump 实测 |
| 208 | Bootstrap 与恢复 | 已实现（脚本，未做空机演练） | `deploy/bootstrap.sh` | `bash -n deploy/bootstrap.sh`；空机恢复演练待做 |

## 未实现或环境限制汇总

- 正式库已迁移 v2 并常驻运行；异地加密备份与空机恢复演练待 Taro 批准后做。
- UZI 客户端未接实盘脚本，待双跑批准。
- `audit_runs` 目前无写入路径，`GET /api/v1/audits` 空表返回空数组。
- `positions` 仅实现成交确认初始投影，无卖出/结算状态与持仓合并更新。
- 鉴权仅为 Bearer 占位，无用户体系/密钥轮换；无自动迁移；无队列/分布式事务。
- 交易规则与 UZI Python 未修改。
