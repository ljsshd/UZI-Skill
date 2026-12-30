# Ledger（LEDGER-P0 第一批）

Go 台账程序骨架：Gin HTTP 服务 + `ledgerctl` 历史台账审计/修复计划工具 + 纯函数领域逻辑 + PostgreSQL 迁移/sqlc 查询 + systemd/备份示例。模块为 `ledger`。

## 关键设计约束

- **append-only 事件表**：`ledger_events` 禁止 UPDATE/DELETE；纠错只追加 `VOID_SETTLEMENT` / `CORRECTION`。迁移中包含防改删触发器，并附 `REVOKE UPDATE, DELETE` 注释。
- **金额禁止 float64**：结算金额使用整数分 `ledger.Money`（`int64` cents，严格十进制字符串解析）；历史分数/价格等只读字段使用精确十进制字符串 `ledger.Decimal`。
- **交易日历**：`expected_exit_date` 由交易日历计算下一交易日；内置 2026-12-25 下一交易日为 2026-12-28，2027-01-01 休市、01-04 开市；日历缺失报错。
- **结算价日期校验**：只有价格日期等于 `expected_exit_date` 才接受；不匹配拒绝并留 `settlement_gaps` 缺口（例如 12-25 预期 12-28、收到 12-29 价格会被拒收，不猜真实价）。
- **幂等**：`UNIQUE(source, idempotency_key)`；同键同内容重放，同键异内容返回 409 冲突。
- **未确认不记成交**：未确认状态机不产生成交记录。
- **每日候选上限**：单日候选超过 10 个拒绝；同批重复代码拒绝。
- **无 DB 不假成功**：未配置 / 不可用 DB 时 `/readyz` 与写入端点返回 503；`repair apply/rollback` 无 `DATABASE_URL` 明确报错并非 0 退出。

## 目录结构

- `cmd/server/main.go`：服务入口（`/healthz`、`/readyz`、`/version`、Bearer 鉴权占位、`POST /api/v1/candidates/batch`、`POST /api/v1/settlements/submit`）。
- `cmd/ledgerctl/main.go`：CLI 入口（`import audit`、`repair dry-run/apply/rollback`、`version`）。
- `internal/api`：路由、鉴权中间件、请求校验与日期拒收。
- `internal/ledger`：金额/十进制、候选校验、状态机、幂等哈希。
- `internal/calendar`：内置/文件交易日历与下一交易日计算。
- `internal/settlement`：结算校验与缺口生成。
- `internal/audit`：旧台账只读解析与确定性审计报告。
- `internal/ingest`：修复计划生成、plan_hash 校验、应用/回滚。
- `internal/store`：pgx 存储与修复事件写入。
- `internal/config`：环境变量配置。
- `db/migrations/0001_init.sql`：goose 初始化迁移（事件、导入、修复、审计、日历、回执、持仓、候选、缺口等表）。
- `db/queries/` + `sqlc.yaml`：sqlc 查询源与配置。
- `deploy/ledger-server.service`、`deploy/backup.sh`：systemd 与逻辑备份示例。
- `testdata/sample_ledger.json`：审计示例输入。

## 环境与配置

参考 `.env.example`：

```bash
PORT=8080
LEDGER_VERSION=0.1.0
DATABASE_URL=postgres://ledger:ledger@127.0.0.1:5432/ledger?sslmode=disable
LEDGER_API_TOKEN=change-me
```

`DATABASE_URL` 为空时服务仍可启动，但 `/readyz` 和写接口返回 503。`LEDGER_API_TOKEN` 非空时 `/api/v1/*` 需要 `Authorization: Bearer <token>`；为空为本地开发占位放行，生产必须设置。

## 构建与测试

```bash
go build ./...
go test ./...
go vet ./...
# 或
make build test vet
```

## 运行服务

```bash
go run ./cmd/server
# 或 make run-server
```

示例：

```bash
curl -s http://127.0.0.1:8080/healthz
curl -s http://127.0.0.1:8080/readyz
curl -s http://127.0.0.1:8080/version
```

## 历史台账审计

```bash
go run ./cmd/ledgerctl import audit --file testdata/sample_ledger.json
# 可选自定义日历：
go run ./cmd/ledgerctl import audit --file testdata/sample_ledger.json --calendar path/to/calendar.json
# 或：
make audit FILE=testdata/sample_ledger.json
```

只读解析 `rows` 数组（或顶层数组），输出确定性 JSON 报告（无时间戳、集合有序）：文件 sha256、总行数、分档计数、已结算数、缺口数、污染行（`nextDate != date` 的下一交易日）、重复 `date+code`。重复运行结果一致。

## 修复计划与应用

```bash
# 生成修复计划：污染行标 VOID_SETTLEMENT 并留缺口，不猜真实价，含 plan_hash
go run ./cmd/ledgerctl repair dry-run \
  --file testdata/sample_ledger.json --out plan.json

# 仅在配置 DATABASE_URL 时追加事件；无 DB 明确报错退出非 0
DATABASE_URL='postgres://...' go run ./cmd/ledgerctl repair apply --plan plan.json

# 追加补偿事件占位回滚；同样需要 DATABASE_URL
DATABASE_URL='postgres://...' go run ./cmd/ledgerctl repair rollback --plan plan.json
```

## 数据库迁移

```bash
goose -dir db/migrations postgres "$DATABASE_URL" up
# 或 make migrate-up
sqlc generate  # 可选，需安装 sqlc
```

## 部署示例

```bash
sudo cp deploy/ledger-server.service /etc/systemd/system/ledger-server.service
sudo systemctl daemon-reload && sudo systemctl enable --now ledger-server

DATABASE_URL=... BACKUP_DIR=/var/backups/ledger ./deploy/backup.sh
```
