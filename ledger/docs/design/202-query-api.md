# 202 只读查询 API

## 目的 / 非目标
- 目的：为 Vue 只读面板提供 dashboard、候选、持仓、缺口、审计列表查询；统一 JSON 信封 `{"items":[...],"count":n}`（dashboard 为单对象）；金额/分数十进制字符串，无 DB 一律 503。
- 非目标：不提供写接口；不实现分页游标/总数统计（仅 limit）；不实现前端页面。
- 已知缺口/未实现项：
  - `GET /api/v1/audits` 只读 `audit_runs`；当前无任何写入路径，空表返回 `{"items":[],"count":0}`。
  - `positions` 仅有成交确认写入的初始投影；无卖出/结算投影更新逻辑，也无持仓明细聚合。
  - 列表无 offset/游标分页，只有 limit（默认 100，上限 500）；候选查询 `band` 为精确匹配；无全文搜索。
  - `gaps`、`audits` 的 created_at 为 UTC RFC3339 字符串；时间精度到秒。
  - `positions` 新增列 `entry_id/expected_exit_date/calendar_id` 由迁移 0002 补齐；旧数据该三列可能为 null。

## 接口
均位于 `/api/v1` Bearer 鉴权组：
- `GET /dashboard`：`candidates_total`、`candidates_by_band`（空 band 归 `"unknown"`）、`gaps_open`、`gaps_total`、`positions_total`、`recent_events`（最近 10 条，按 id 倒序，字段 id/event_id/event_type/source/aggregate_type/aggregate_id/created_at RFC3339）、`calendar`（id/version/coverage_start/coverage_end/count=9040）。
- `GET /candidates?date=YYYY-MM-DD&band=A&limit=100`：字段 date/code/name/score/coverage/band/buy_price/stop/target/source/created_at；score/coverage 用 NUMERIC→文本，NULL 为 null；金额 cents→十进制字符串；排序 `candidate_date DESC, code ASC`。
- `GET /positions?status=CONFIRMED&limit=100`：字段 code/name/opened_date/quantity/avg_cost（字符串）/status/expected_exit_date/calendar_id/entry_id/updated_at；排序 id DESC。
- `GET /gaps?status=OPEN&limit=100`：字段 id/code/entry_date/expected_exit_date/received_price_date/reason/status/created_at；排序 id DESC。
- `GET /audits?limit=100`：字段 id/file_sha256/calendar_id/report（原样 JSON，可选带上，omitempty）/created_at；排序 id DESC。

## 数据
- 读取表：`daily_candidates`、`settlement_gaps`、`positions`、`ledger_events`、`audit_runs`。
- 对应 sqlc 查询源：`db/queries/dashboard.sql`、`candidates.sql`、`positions.sql`、`settlements.sql`、`audit.sql`。
- store 方法：`Dashboard`、`ListCandidates`、`ListPositions`、`ListGaps`、`ListAudits`；Backend 接口同步扩展。

## 校验
- `date` 可选，出现时必须为合法 `YYYY-MM-DD`，否则 400 `invalid_date`。
- `limit` 可选，默认 100；解析失败、`<=0` 或 `>500` 返回 400 `invalid_limit`。
- `band`/`status` 做去空白精确过滤；空表示不过滤。
- 所有查询必须走鉴权中间件；响应数组非 nil。

## 失败处理
- backend 为 nil（未配置 DB）：503 `{"error":"database_unavailable"}`。
- DB 查询错误：503 `database_unavailable`，不返回空数组伪装成功。
- 参数非法：400 对应错误码，不查询 DB。
- 单测 fake 覆盖有数据返回、金额为字符串、无 DB 503、参数非法 400、DB 错误 503。

## 验收
- 单测：`internal/api/server_test.go` 的 `TestQueryEndpointsDataAndNoDB`、`TestQueryEndpointsValidationAndNoDB`。
- 集成测试（需 PG）：⑤ dashboard/candidates/positions/gaps 有数据返回且金额为字符串；audits 空表返回 `items:[]`；⑥ readyz schema。
- 本机 Box 无 PG，集成测试仅编译并 skip。

## 变更记录
- 第二批新增：查询 DTO 包 `internal/query`、store 查询方法、api handler、sqlc 源文件；补齐 positions 迁移列依赖 0002。
