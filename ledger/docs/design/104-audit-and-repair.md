# 104 历史台账审计与修复

## 目的 / 非目标
- 目的：只读解析旧台账 JSON，生成确定性审计报告；对污染结算行生成修复计划（`VOID_SETTLEMENT` + 留缺口），校验 `plan_hash` 后追加事件应用/回滚。
- 非目标：不修改/删除历史事件；不猜真实结算价；不重写 UZI Python 交易规则；审计目前无数据库写入路径，`audit_runs` 为空时查询返回空数组。
- 已知缺口：`audit_runs` / `audit_findings` 表存在且 sqlc 源已定义写入语句，但 `ledgerctl import audit` 只输出报告不落库；无 HTTP 审计写入端点；真实 PG 上的 repair apply/rollback 需 Muse 本地验收。

## 接口
- CLI：`ledgerctl import audit --file <ledger.json> [--calendar <calendar.json>]`
- CLI：`ledgerctl repair dry-run --file ... --out <plan.json> [--calendar ...]`
- CLI：`ledgerctl repair apply|rollback --plan <plan.json>`（需要 `DATABASE_URL`，否则非 0 退出）。
- 查询：`GET /api/v1/audits` 返回 `audit_runs` 列表（空表返回 `{"items":[],"count":0}`）。

## 数据
- 输入：旧台账 `rows`（顶层数组或 `{"rows":[...]}`），数值字段用 `ledger.Decimal` 精确文本解析。
- 输出报告：`file_sha256`、`calendar_id`、总行数、分档计数、已结算数、缺口数、污染行、重复组；无时间戳、集合有序。
- 修复计划：`version`、`file_sha256`、`calendar_id`、`items`（`VOID_SETTLEMENT`、`keep_gap=true`、gap 日期）、`plan_hash`（空白哈希后规范 JSON 的 sha256）。
- DB：`repair_runs`（`UNIQUE(plan_hash, mode)`）、`ledger_events` 追加 `VOID_SETTLEMENT`/`CORRECTION`、`settlement_gaps`（部分唯一索引去重）。

## 校验
- 每行日期合法且日历覆盖；`nextDate` 不等于日历下一交易日即污染行。
- `VerifyPlan` 校验版本、动作、gap 字段与 `plan_hash` 完整性；篡改计划拒绝。
- 只读报告确定性：重复运行输出一致。

## 失败处理
- 无 `DATABASE_URL`：`repair apply/rollback` 明确报错并非 0 退出，不输出成功 JSON。
- 计划哈希不匹配/无效：非 0 退出并报告 plan_hash 错误。
- DB 写入失败：非 0 退出，不报告成功。
- 查询端点无 DB/DB 错误：503 `database_unavailable`。

## 验收
- 单测：`internal/audit/audit_test.go`、`internal/ingest/repair_test.go`、`cmd/ledgerctl/main_test.go`。
- 验收命令：`go run ./cmd/ledgerctl import audit --file testdata/sample_ledger.json` 输出 `calendar_id` 为 `builtin-1990-2027`，污染判定与第一批一致（1 条污染、1 组重复、1 个缺口）。
- 集成测试（需 PG）：`ledger_events` 改删被触发器拒绝；repair 应用/回滚未在本批集成测试中新增（实际需 PG 验收）。

## 变更记录
- 第一批：审计报告、修复计划、CLI、无 DB 拒绝。
- 第二批：日历切换为内置全量集合后 `calendar_id` 变为 `builtin-1990-2027`；新增审计列表只读查询与 sqlc 源；缺口插入改为幂等冲突忽略。
