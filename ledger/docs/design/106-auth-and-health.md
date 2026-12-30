# 106 鉴权、健康检查与启动校验

## 目的 / 非目标
- 目的：提供基线健康/版本端点、`/api/v1` Bearer 占位鉴权、`/readyz` 数据库与 schema 版本检查；启动时校验数据库 schema，不自动迁移。
- 非目标：不实现用户体系、登录、令牌轮换、RBAC、审计登录；不做 TLS 终止；不自动执行迁移。
- 环境限制：本机 Box 无 PostgreSQL，DB 可达与真实启动校验由单测/fake 与集成测试（Muse 本地）覆盖。

## 接口
- `GET /healthz`：200 `{"status":"ok"}`（进程存活）。
- `GET /version`：200 `{"service":"ledger","version":...}`。
- `GET /readyz`：
  - 无 DB：503 `{"status":"not_ready","database":"unconfigured"}`
  - Ping 失败/版本查询失败：503 `{"status":"not_ready","database":"unavailable"}`
  - schema 版本 != `config.ExpectedSchemaVersion`（当前 2）：503 `{"status":"not_ready","database":"schema_mismatch","schema_version":n,"expected_schema_version":2}`
  - 正常：200 `{"status":"ready","database":"ok","schema_version":2}`
- `/api/v1/*`：`BearerAuth(cfg.APIToken)`；`LEDGER_API_TOKEN` 为空时开发放行，生产必须设置；token 不匹配/缺失返回 401。
- 配置：`LEDGER_ADDR` 优先；否则 `PORT` 绑定 `127.0.0.1:<PORT>`；默认 `127.0.0.1:8080`（不再默认绑全部网卡）。

## 数据
- `goose_db_version`：`store.SchemaVersion(ctx)` 查询已应用最大 `version_id`；表不存在返回 0。
- `config.ExpectedSchemaVersion = 2`，与 `db/migrations/0001_init.sql` + `0002_entry_confirm.sql` 对齐；新增迁移时须同步。

## 校验
- 启动时若配置了 `DATABASE_URL` 且可达：查询 schema 版本，`< 2` 或查询失败时明确日志报错、非 0 退出，不接流量、不自动迁移。
- DB 不可达：保持降级启动，backend 为 nil，`/readyz` 与写入/查询端点返回 503。
- 迁移仅通过 goose 手工执行，服务不修改 schema。

## 失败处理
- 鉴权失败 401 `{"error":"unauthorized"}`。
- 未配置 DB 的所有查询/写入端点 503 `database_unavailable`（不返回编造/空成功）。
- schema 不匹配 `/readyz` 503 并报告实际/期望版本。

## 验收
- 单测：`internal/api/server_test.go`（health/version/readyz、schema mismatch、401、无 DB 503）；`internal/config/config_test.go`（LEDGER_ADDR/PORT 默认绑定）。
- 集成测试（需 PG）：⑥ `SchemaVersion >= 2`，`/readyz` 200 且 `schema_version=2`。
- 实际启动：`LEDGER_ADDR=127.0.0.1:8080 go run ./cmd/server`。

## 变更记录
- 第一批：`/healthz`、`/readyz`、`/version`、Bearer 占位、无 DB 降级。
- 第二批：`/readyz` 增加 schema 校验；启动 schema 版本强制校验；Backend 扩展 `SchemaVersion`；新增 `LEDGER_ADDR` 与 loopback 默认绑定。
