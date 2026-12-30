# LEDGER-P0 第一批交付说明

模块：`ledger`（Go + Gin + pgx/sqlc 源文件；未改已有业务代码，除补全本文件与 README）。工作目录 `/data/workspace/ledger-go`。

## 文件清单

源码与配置：

- `BRIEF.md`
- `README.md`（本次补全）
- `DELIVERY.md`（本文件）
- `go.mod`、`go.sum`
- `Makefile`、`.env.example`、`sqlc.yaml`
- `cmd/server/main.go`
- `cmd/ledgerctl/main.go`、`cmd/ledgerctl/main_test.go`
- `internal/api/server.go`、`internal/api/calendar.go`、`internal/api/server_test.go`
- `internal/audit/audit.go`、`internal/audit/audit_test.go`
- `internal/calendar/calendar.go`、`internal/calendar/calendar_test.go`
- `internal/config/config.go`
- `internal/ingest/repair.go`、`internal/ingest/repair_test.go`
- `internal/ledger/candidates.go`、`internal/ledger/idempotency.go`、`internal/ledger/money.go`、`internal/ledger/state.go`、`internal/ledger/ledger_test.go`
- `internal/settlement/settlement.go`、`internal/settlement/settlement_test.go`
- `internal/store/store.go`

数据库与部署：

- `db/migrations/0001_init.sql`
- `db/queries/audit.sql`、`calendar.sql`、`candidates.sql`、`events.sql`、`ingest.sql`、`settlements.sql`
- `deploy/ledger-server.service`
- `deploy/backup.sh`

测试数据与日志：

- `testdata/sample_ledger.json`
- `ds4b.log`（保留未删除）

## 实跑 audit 命令与输出原文

命令：

```bash
go run ./cmd/ledgerctl import audit --file testdata/sample_ledger.json
```

输出原文：

```json
{
  "file_sha256": "79874b8df17d50982c06a1216779e471ef0dd7551633ed3df6c15daaf54ec970",
  "calendar_id": "builtin-2026-2027",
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
```

结果符合预期：12-25 行的 `nextDate=2026-12-29` 被标为污染行（预期下一交易日 2026-12-28）；重复 `date+code` 1 组；缺口 1 行；报告无时间戳，重复运行结果一致。

## 测试与构建结果原文

`go test -count=1 ./...`：

```text
ok  	ledger/cmd/ledgerctl	0.005s
?   	ledger/cmd/server	[no test files]
ok  	ledger/internal/api	0.008s
ok  	ledger/internal/audit	0.010s
ok  	ledger/internal/calendar	0.004s
?   	ledger/internal/config	[no test files]
ok  	ledger/internal/ingest	0.002s
ok  	ledger/internal/ledger	0.002s
ok  	ledger/internal/settlement	0.002s
?   	ledger/internal/store	[no test files]
```

`go vet ./...`：无输出，退出码 0。

`go build ./...`：无输出，退出码 0。

## 未做事项（不在本批范围或受环境限制）

1. **未连接真实 PostgreSQL 实跑**：本环境未提供数据库，`migrations` 未实际执行，`repair apply/rollback` 未对真实 DB 写入验证；无 `DATABASE_URL` 的拒绝行为已由单测覆盖。
2. **未运行 sqlc generate / goose 迁移**：已提供 `db/migrations/0001_init.sql`、`db/queries/*.sql` 与 `sqlc.yaml`，待有 PostgreSQL/sqlc/goose 环境执行。
3. **Vue3 前端**：后批交付。
4. **UZI Python 重构/API 对接**：明确不重构，后续通过 API 对接。
5. **真实下单与交易规则修改**：按约束未做。
6. **任何凭据/密钥操作与 GitHub 推送**：按约束未做，等待 Muse 验收后推送。
7. **生产级鉴权**：仅 Bearer 鉴权中间件占位，不含用户体系、密钥轮换等。
8. **备份/systemd 实机验证**：仅提供示例文件，未在目标主机安装/运行。
