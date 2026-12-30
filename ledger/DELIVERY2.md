# DELIVERY2 — 台账后端第二批交付记录

工作目录：`ledger/`（仅修改本目录内文件，未删除 `../BRIEF2.md`，未新增第三方依赖，未修改 `db/migrations/0001_init.sql`）。

## 完成项总览

1. **日历全量内置**：`scripts/gen_calendar.py` 从 `calendar.json` 生成 `internal/calendar/data/trading_days.csv`（9040 行）与 `metadata.json`（`builtin-1990-2027` / `v1` / sha256 `5592b553198a756090b2c8a7cbec118d201906e99b29a2f8ffb2b8a67916a3b4`）；`internal/calendar/calendar.go` 使用 `go:embed`，启动校验 count/sha256/覆盖/格式/递增/去重（不一致 panic），新测试覆盖指定节假日、跨年、边界与 metadata 完整性；保留旧 `New`/`LoadFile` 文件日历行为。
2. **只读查询 API**：`GET /api/v1/{dashboard,candidates,positions,gaps,audits}`，统一 `{"items":[...],"count":n}`，金额/分数十进制字符串，`limit` 默认 100/上限 500，无 DB/DB 错误 503 `database_unavailable`；新增 `internal/query` DTO、store 查询与 `db/queries/*.sql` 源。
3. **成交确认 + 迁移 0002**：`POST /api/v1/entries/confirm` 仅接受 `confirmed=true`（否则 422 `unconfirmed_entry_not_recorded` 且不写库），按内置日历锁定并返回 `expected_exit_date`/`calendar_id`，单事务写回执+`ENTRY_CONFIRMED` 事件+`trade_entries`+`positions` 投影，支持 201/200 重放/409 冲突；`0002_entry_confirm.sql` 含 Up/Down，不改 0001；`SaveGap`/`ApplyRepair` 增加缺口部分唯一索引冲突忽略。
4. **集成测试与迁移校验**：`db/db.go` embed 迁移；集成测试 `//go:build integration`，解析 goose Up 的 StatementBegin/End，每轮唯一 schema 隔离并 DROP；仅当设置 `TEST_DATABASE_URL` 时运行，否则 skip；`store.OpenWithSchema`、`store.SchemaVersion`；`/readyz` 与启动强制校验 `ExpectedSchemaVersion=2`（不自动迁移）；新增 `LEDGER_ADDR` 与 loopback 默认绑定及配置单测。
5. **文档**：新增 `docs/design/` 10 篇设计文档与索引 `README.md`；更新根 `README.md`、`.env.example`、`deploy/ledger-server.service`。
6. **验收**：本机实跑命令输出见下。

## 变更文件清单

### 新增
- `scripts/gen_calendar.py`
- `internal/calendar/data/trading_days.csv`
- `internal/calendar/data/metadata.json`
- `db/db.go`
- `db/migrations/0002_entry_confirm.sql`
- `db/queries/dashboard.sql`
- `db/queries/entries.sql`
- `db/queries/positions.sql`
- `internal/query/query.go`
- `internal/store/query.go`
- `internal/store/entries.go`
- `internal/api/query.go`
- `internal/api/entries.go`
- `internal/api/integration_test.go`
- `internal/config/config_test.go`
- `docs/design/101-events-and-idempotency.md`
- `docs/design/102-candidate-batch.md`
- `docs/design/103-settlement-and-gaps.md`
- `docs/design/104-audit-and-repair.md`
- `docs/design/105-money-and-decimal.md`
- `docs/design/106-auth-and-health.md`
- `docs/design/201-calendar.md`
- `docs/design/202-query-api.md`
- `docs/design/203-entry-confirm.md`
- `docs/design/204-integration-and-migration-check.md`
- `docs/design/README.md`
- `DELIVERY2.md`

### 修改 / 重写
- `internal/calendar/calendar.go`、`internal/calendar/calendar_test.go`（重写为嵌入日历）
- `internal/store/store.go`（缺口插入 ON CONFLICT 部分唯一索引）
- `internal/config/config.go`（`ExpectedSchemaVersion=2`、`LEDGER_ADDR` loopback 绑定）
- `internal/api/server.go`（Backend 扩展、路由、readyz schema 校验、结算缺口失败 503）
- `internal/api/server_test.go`（扩展 fake 与全部新端点/失败分支单测）
- `cmd/server/main.go`（启动 schema 校验、监听地址日志）
- `db/queries/candidates.sql`、`audit.sql`、`settlements.sql`（新增/对齐查询）
- `README.md`、`.env.example`、`deploy/ledger-server.service`
- `gofmt -w cmd internal` 顺带统一了 5 个第一批文件的格式（无逻辑改动）：`internal/ingest/repair.go`、`internal/ingest/repair_test.go`、`internal/ledger/candidates.go`、`internal/settlement/settlement.go`、`internal/settlement/settlement_test.go`

## 实跑验收输出（原文）

### 格式 / 构建 / vet / 单测

```text
$ gofmt -l cmd internal
[exit=0]
$ go build ./... && go vet ./... && go test -count=1 ./...
ok  	ledger/cmd/ledgerctl	0.005s
?   	ledger/cmd/server	[no test files]
?   	ledger/db	[no test files]
ok  	ledger/internal/api	0.020s
ok  	ledger/internal/audit	0.009s
ok  	ledger/internal/calendar	0.015s
ok  	ledger/internal/config	0.006s
ok  	ledger/internal/ingest	0.004s
ok  	ledger/internal/ledger	0.002s
?   	ledger/internal/query	[no test files]
ok  	ledger/internal/settlement	0.004s
?   	ledger/internal/store	[no test files]
[exit=0]
```

### 集成测试编译 + 无 PG skip

```text
$ go vet -tags integration ./... && go test -tags integration -count=1 ./...
ok  	ledger/cmd/ledgerctl	0.014s
?   	ledger/cmd/server	[no test files]
?   	ledger/db	[no test files]
ok  	ledger/internal/api	0.016s
ok  	ledger/internal/audit	0.004s
ok  	ledger/internal/calendar	0.006s
ok  	ledger/internal/config	0.004s
ok  	ledger/internal/ingest	0.004s
ok  	ledger/internal/ledger	0.002s
?   	ledger/internal/query	[no test files]
ok  	ledger/internal/settlement	0.004s
?   	ledger/internal/store	[no test files]
[exit=0]
$ go test -tags integration -count=1 -run TestIntegrationEndToEnd -v ./internal/api
=== RUN   TestIntegrationEndToEnd
    integration_test.go:113: TEST_DATABASE_URL not set; skipping integration test
--- SKIP: TestIntegrationEndToEnd (0.00s)
PASS
ok  	ledger/internal/api	0.020s
[exit=0]
```

### 审计 CLI 示例（内置日历 id + 污染判定不变）

```text
$ go run ./cmd/ledgerctl import audit --file testdata/sample_ledger.json
{
  "file_sha256": "79874b8df17d50982c06a1216779e471ef0dd7551633ed3df6c15daaf54ec970",
  "calendar_id": "builtin-1990-2027",
  "total_rows": 3,
  "band_counts": {
    "A": 2,
    "B": 1
  },
  "settled_count": 2,
  "gap_count": 1,
  "pollution_count": 1,
  "duplicate_group_count": 1,
  "duplicate_row_count": 2,
  "pollution_rows": [
    {
      "row_index": 0,
      "date": "2026-12-25",
      "code": "600000",
      "name": "浦发银行",
      "next_date": "2026-12-29",
      "expected_next_date": "2026-12-28",
      "reason": "nextDate is not the next trading day after date (polluted settlement sample)"
    }
  ],
  "duplicates": [
    {
      "date": "2026-12-25",
      "code": "600000",
      "row_indices": [
        0,
        1
      ],
      "count": 2
    }
  ],
  "gaps": [
    {
      "row_index": 2,
      "date": "2026-12-28",
      "code": "000001",
      "reason": "failure: sample unsettled gap"
    }
  ]
}
[exit=0]
```

## 未完成 / 未实跑项与原因

- **真实 PostgreSQL 集成测试未在本机实跑**：Box 无 PostgreSQL，仅验证 `go vet -tags integration ./...` 与 `go test -tags integration -count=1 ./...` 编译通过且无 `TEST_DATABASE_URL` 时 skip（上面有 SKIP 原文）。需在 Muse 本地设置 `TEST_DATABASE_URL` 后运行 `go test -tags integration -count=1 ./internal/api`（每轮自动建/删隔离 schema）；正式库迁移（`goose ... up` 应用 0002）也尚未执行。
- **Vue 只读前端未实现**：查询 API 已就绪，前端页面不在本任务实现范围内/未做。
- **审计运行无 DB 写路径**：`GET /api/v1/audits` 只读 `audit_runs`，当前 `ledgerctl import audit` 不落库，空表返回 `{"items":[],"count":0}`。
- **持仓仅初始确认投影**：`positions` 无卖出/结算状态更新与同代码合并逻辑。
- **鉴权仅为 Bearer 占位**：无用户体系/密钥轮换；无自动迁移；未修改 UZI Python 交易规则；未推送 GitHub。
