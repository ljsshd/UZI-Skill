# 102 每日候选批次

## 目的 / 非目标
- 目的：接收 UZI 每日候选批次，校验单日上限与批内重复，原子写入回执/导入批次/候选表，并支持幂等重放。
- 非目标：不在本服务计算候选分数或选股规则；不做跨日策略回测；不修改 UZI Python。

## 接口
- `POST /api/v1/candidates/batch`（Bearer 鉴权）
- 请求：`{"source","idempotency_key","candidates":[{"date","code","name?","score?","coverage?","band?","buy_price?","stop?","target?"}]}`
- 响应：201 accepted / 200 replayed（含 source/idempotency_key/count）/ 409 idempotency_conflict / 400 校验错误 / 503 database_unavailable。
- 查询：`GET /api/v1/candidates?date=YYYY-MM-DD&band=A&limit=100`（见 202）。

## 数据
- `ingest_receipts`：幂等回执（`UNIQUE(source, idempotency_key)`）。
- `import_batches`：批次记录（`UNIQUE(source, idempotency_key)`，report 含 `candidate_count`）。
- `daily_candidates`：`UNIQUE(candidate_date, code)`，重复候选 `ON CONFLICT DO NOTHING`；分数/覆盖率为 `NUMERIC`，金额列为 BIGINT 分。
- 写入逻辑使用单事务：回执 + import_batches + 逐条 daily_candidates。

## 校验
- `source`、`idempotency_key` 必填；批次非空。
- 日期严格 `YYYY-MM-DD`；`code` 必填；价格不得为负。
- 同日候选最多 10 个（`too_many_daily_candidates`）；同批 `date+code` 重复拒绝（`duplicate_candidate`）。
- 金额通过 `ledger.Money` 十进制字符串解析为整数分，不用 float64。

## 失败处理
- 参数/校验错误 400，错误码沿用 `invalid_json`、`invalid_request`、`invalid_candidates`、`too_many_daily_candidates`、`duplicate_candidate`。
- 无 DB 或 DB 错误 503 `database_unavailable`；幂等冲突 409。
- 事务失败回滚，不留下半批数据。

## 验收
- 单测：`internal/ledger/ledger_test.go` 候选上限/重复；`internal/api/server_test.go` 批次幂等与无 DB 503。
- 集成测试（需 PG）：① 批次首写 201、重放 200、异内容 409，`daily_candidates` 与回执各仅 1 条。
- 查询 API 可返回候选行且金额为字符串（见 202）。

## 变更记录
- 第一批：候选批次写入与校验、幂等重放。
- 第二批：新增只读候选查询 API 与 sqlc 查询源；未改交易规则。
