# 204 集成测试与迁移校验

## 目的 / 非目标
- 目的：提供带 `//go:build integration` 的真实 PostgreSQL 端到端测试；每轮用唯一 schema 隔离、嵌入并解析 goose Up 段应用全部迁移、结束 DROP SCHEMA CASCADE；提供 `SchemaVersion` 与服务启动/readyz 迁移版本校验。
- 非目标：不在测试中运行 goose CLI；不自动迁移生产库；本机 Box 无 PostgreSQL，不实跑真实 PG 集成（仅编译 + 未设 `TEST_DATABASE_URL` 时 skip）。

## 接口
- 集成测试：`internal/api/integration_test.go`，构建标签 `//go:build integration`；读取 `TEST_DATABASE_URL`，未设置调用 `t.Skip`。
- 迁移嵌入：`ledger/db` 包 `MigrationFiles()` / `MigrationSQL(path)`（`go:embed migrations/*.sql`）。
- schema 隔离：`store.OpenWithSchema(ctx, dsn, schema)` 将连接 `search_path` 设为指定 schema（校验合法标识符）；生产仍用 `store.Open`。
- 版本查询：`store.SchemaVersion(ctx) int` 读取 `goose_db_version` 中已应用最大 `version_id`；表不存在返回 0。
- 服务端：`config.ExpectedSchemaVersion = 2`；`cmd/server` 在 DB 可达时校验，低于期望或查询失败非 0 退出；`/readyz` 返回 schema_mismatch 或带 `schema_version`。

## 数据
- 每轮 schema 名 `itest_<unixnano>`；测试内先建 `goose_db_version` 表，逐文件解析 `-- +goose Up` 与 `-- +goose StatementBegin/End` 执行，并插入版本记录；结束 `DROP SCHEMA ... CASCADE`。
- 测试使用真实 `store.Store` + `api.NewRouter`，通过 httptest 走完整 HTTP 接口。
- 迁移 SQL 源保持 `db/migrations/0001_init.sql`（不可改）与 `0002_entry_confirm.sql`（只追加，含 Down）。

## 校验 / 覆盖
① 候选批次首写 201、同键重放不重复、同键异内容 409；
② entries/confirm 写入、重放、未确认不落库；
③ 结算错日两次 422 且 `settlement_gaps` 仅 1 条；
④ `ledger_events` UPDATE/DELETE 被触发器拒绝；
⑤ dashboard/candidates/positions/gaps 查询有数据且金额为字符串，audits 空返回 `[]`；
⑥ `SchemaVersion >= 2` 且 `/readyz` 报 `schema_version=2`。
- 另由单测覆盖 readyz schema_mismatch 503 与启动配置。

## 失败处理
- 未设 `TEST_DATABASE_URL`：集成测试 skip，不失败。
- 连接/迁移/断言失败：测试失败并输出迁移 SQL 定位。
- 应用启动 schema 版本不足：日志明确报错并退出非 0；不自动迁移、不接流量。
- DB 不可达：保持降级启动，`/readyz` 503。

## 验收
- Box 实跑：
  - `go vet -tags integration ./...` 无输出退出 0。
  - `go test -tags integration -count=1 ./...` 无 `TEST_DATABASE_URL` 时集成测试 skip 且其余通过。
- Muse 本地（真实 PG）：
  - `TEST_DATABASE_URL=postgres://... go test -tags integration -count=1 ./...` 全部通过。
- 未做项：本机无 PG 未实际执行迁移/集成写库；正式库尚未迁移，需按 `goose -dir db/migrations postgres "$DATABASE_URL" up` 执行并由人工验收。

## 变更记录
- 第二批新增：`db` embed 包、`OpenWithSchema`、`SchemaVersion`、集成测试、启动/readyz schema 校验。
