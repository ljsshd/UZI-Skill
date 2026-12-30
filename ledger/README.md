# Ledger（LEDGER-P0 第一批 + 第二批）

Go 台账后端：Gin HTTP 服务 + `ledgerctl` 历史台账审计/修复计划工具 + 纯函数领域逻辑 + PostgreSQL 迁移/sqlc 查询 + systemd/备份示例。模块为 `ledger`。

## 关键设计约束

- **append-only 事件表**：`ledger_events` 禁止 UPDATE/DELETE；纠错只追加 `VOID_SETTLEMENT` / `CORRECTION`，成交确认追加 `ENTRY_CONFIRMED`。迁移中包含防改删触发器。
- **金额禁止 float64**：金额一律整数分 `ledger.Money`（`int64` cents，严格十进制字符串解析/输出）；分数/覆盖率等只读字段使用精确十进制字符串 `ledger.Decimal`；查询 JSON 金额均为十进制字符串。
- **交易日历全量内置**：`internal/calendar/data/trading_days.csv`（9040 个交易日，1990-12-19..2027-12-31）与 `metadata.json` 通过 `go:embed` 编入二进制，启动校验 count/sha256/覆盖一致；`IsTradingDay`/`NextTradingDay` 按显式集合判定，覆盖外/无下一交易日返回 `ErrCalendarMissing`，不按工作日猜。`calendar.New`/`LoadFile` 旧文件规格保留。
- **结算价日期校验**：只有价格日期等于 `expected_exit_date` 才接受；不匹配 422 拒收并留 `settlement_gaps` 缺口（部分唯一索引去重）；缺口保存失败/无 DB 返回 503，不假装已留缺口。
- **幂等**：`UNIQUE(source, idempotency_key)`；同键同内容重放返回原结果，同键异内容 409 `idempotency_conflict`。
- **未确认不记成交**：`POST /api/v1/entries/confirm` 仅接受 `confirmed=true`，否则 422 `unconfirmed_entry_not_recorded` 且不写数据。
- **每日候选上限**：单日候选超过 10 个拒绝；同批重复代码拒绝。
- **无 DB 不假成功**：未配置 / 不可用 DB 时 `/readyz`、查询端点与写入端点返回 503 `database_unavailable`；`repair apply/rollback` 无 `DATABASE_URL` 明确报错并非 0 退出。
- **迁移版本校验**：服务期望 schema 版本为 2（`config.ExpectedSchemaVersion`）；DB 可达但版本低于期望时明确报错非 0 退出，不自动迁移；`/readyz` 版本不符返回 503 `schema_mismatch`。

## 目录结构

- `cmd/server/main.go`：服务入口（`/healthz`、`/readyz`（含 DB + schema 校验）、`/version`、Bearer 鉴权、读写 API）。
- `cmd/ledgerctl/main.go`：CLI 入口（`import audit`、`repair dry-run/apply/rollback`、`version`）。
- `internal/api`：路由、鉴权、查询 API、成交确认、候选/结算校验；集成测试（`//go:build integration`）。
- `internal/ledger`：金额/十进制、候选校验、状态机、幂等哈希。
- `internal/calendar`：内置全量嵌入日历 + 文件日历；数据在 `internal/calendar/data/`。
- `internal/settlement`：结算校验与缺口生成。
- `internal/audit`：旧台账只读解析与确定性审计报告。
- `internal/ingest`：修复计划生成、plan_hash 校验、应用/回滚。
- `internal/query`：API/store 共享只读 DTO（金额字符串）。
- `internal/store`：pgx 存储、查询方法、成交确认事务、schema 版本查询、`OpenWithSchema`。
- `internal/config`：环境变量配置与期望 schema 版本常量。
- `db/migrations/0001_init.sql`：第一批初始化迁移（禁止修改）。
- `db/migrations/0002_entry_confirm.sql`：第二批追加迁移（trade_entries、positions 新列、ENTRY_CONFIRMED、缺口部分唯一索引、Down）。
- `db/db.go` + `db/queries/` + `sqlc.yaml`：迁移 go:embed 与 sqlc 查询源（不要求本机跑 sqlc generate）。
- `scripts/gen_calendar.py`：从 `calendar.json` 生成交易日 CSV 与 metadata（标准库）。
- `docs/design/`：10 份设计文档与索引 `README.md`。
- `deploy/ledger-server.service`、`deploy/backup.sh`：systemd 与逻辑备份示例。
- `testdata/sample_ledger.json`：审计示例输入。

## 环境与配置

参考 `.env.example`：

```bash
# LEDGER_ADDR 优先；未设时使用 PORT 并绑定 loopback 127.0.0.1:<PORT>（默认 127.0.0.1:8080）
LEDGER_ADDR=127.0.0.1:8080
PORT=8080
LEDGER_VERSION=0.1.0
DATABASE_URL=postgres://ledger:ledger@127.0.0.1:5432/ledger?sslmode=disable
LEDGER_API_TOKEN=change-me
```

- 未设 `LEDGER_ADDR` 时只绑定 `127.0.0.1:<PORT>`（默认 `127.0.0.1:8080`），不再默认绑定全部网卡。
- `DATABASE_URL` 为空时服务仍可启动，但 `/readyz`、查询与写接口返回 503。DB 可达但 schema 版本 < 2 时启动失败并退出非 0（先执行迁移）。
- `LEDGER_API_TOKEN` 非空时 `/api/v1/*` 需要 `Authorization: Bearer <token>`；为空为本地开发占位放行，生产必须设置。

## 构建与测试

```bash
gofmt -l cmd internal
go build ./...
go vet ./...
go test -count=1 ./...

# 集成测试（读取 TEST_DATABASE_URL；未设置时 skip）
go vet -tags integration ./...
go test -tags integration -count=1 ./...

# 在本地真实 PostgreSQL 上运行集成测试（每轮自动创建并清理隔离 schema）
TEST_DATABASE_URL='postgres://ledger:ledger@127.0.0.1:5432/ledger?sslmode=disable' \
  go test -tags integration -count=1 ./internal/api
```

## HTTP API

鉴权组 `/api/v1`（Bearer）：

- `POST /api/v1/candidates/batch`：候选批次（幂等）。
- `POST /api/v1/settlements/submit`：结算提交（错日 422 并留缺口；缺口保存失败 503）。
- `POST /api/v1/entries/confirm`：成交确认（仅 `confirmed=true`；422 `unconfirmed_entry_not_recorded`/`invalid_entry_date`/`calendar_missing`；201/200 重放/409 冲突）。
- `GET /api/v1/dashboard`：统计 + 最近 10 条事件 + 内置日历元数据。
- `GET /api/v1/candidates?date=YYYY-MM-DD&band=A&limit=100`：候选列表（`{"items":[...],"count":n}`）。
- `GET /api/v1/positions?status=CONFIRMED&limit=100`：持仓列表。
- `GET /api/v1/gaps?status=OPEN&limit=100`：结算缺口列表。
- `GET /api/v1/audits?limit=100`：审计运行列表（当前无写入路径，空表返回空数组）。

健康与元信息：`GET /healthz`、`GET /readyz`（含 `schema_version`，不匹配 503 `schema_mismatch`）、`GET /version`。

示例：

```bash
curl -s http://127.0.0.1:8080/healthz
curl -s http://127.0.0.1:8080/readyz
curl -s -H 'Authorization: Bearer change-me' http://127.0.0.1:8080/api/v1/dashboard
```

## 交易日历生成

```bash
python3 scripts/gen_calendar.py /data/workspace/ledger-go-batch2/calendar.json internal/calendar/data
```

输出 `trading_days.csv`（每行 `YYYY-MM-DD`，9040 行）与 `metadata.json`（id `builtin-1990-2027`、version `v1`、count、`csv_sha256` 等）。

## 历史台账审计

```bash
go run ./cmd/ledgerctl import audit --file testdata/sample_ledger.json
# 可选自定义日历：
go run ./cmd/ledgerctl import audit --file testdata/sample_ledger.json --calendar path/to/calendar.json
# 或：
make audit FILE=testdata/sample_ledger.json
```

只读解析 `rows` 数组（或顶层数组），输出确定性 JSON 报告：文件 sha256、总行数、分档计数、已结算数、缺口数、污染行（`nextDate` 不等于日历下一交易日）、重复 `date+code`；`calendar_id` 为 `builtin-1990-2027`。重复运行结果一致。

## 修复计划与应用

```bash
go run ./cmd/ledgerctl repair dry-run \
  --file testdata/sample_ledger.json --out plan.json

DATABASE_URL='postgres://...' go run ./cmd/ledgerctl repair apply --plan plan.json
DATABASE_URL='postgres://...' go run ./cmd/ledgerctl repair rollback --plan plan.json
```

## 数据库迁移

```bash
goose -dir db/migrations postgres "$DATABASE_URL" up
# 或 make migrate-up
sqlc generate  # 可选，需安装 sqlc；本批不要求
```

0001 已上线不可改；0002 为追加迁移。服务不自动迁移，请先迁移再启动，否则版本校验失败退出。

## 部署示例

```bash
sudo cp deploy/ledger-server.service /etc/systemd/system/ledger-server.service
sudo systemctl daemon-reload && sudo systemctl enable --now ledger-server

DATABASE_URL=... BACKUP_DIR=/var/backups/ledger ./deploy/backup.sh
```

设计文档索引见 `docs/design/README.md`，第二批交付记录见 `DELIVERY2.md`。
