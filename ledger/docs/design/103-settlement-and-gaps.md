# 103 结算校验与缺口

## 目的 / 非目标
- 目的：结算价日期必须等于交易日历推出的 `expected_exit_date`；错日 422 拒收并记录 `settlement_gaps`，绝不猜价/代价。
- 非目标：不自动补价、不自动平仓、不计算真实结算收益；未确认交易不记成交（状态机与提交校验拒绝）。
- 已知缺口：本批未实现从成交到结算的持仓状态投影更新（positions 仅写入确认投影，结算/卖出投影更新未做）；真实 PG 的结算写入本机未实跑。

## 接口
- `POST /api/v1/settlements/submit`（Bearer）
- 请求：`source, idempotency_key, code, entry_date, expected_exit_date?, price_date, exit_price, exit_reason?, trade_status?`
- 成功：201 accepted / 200 replayed（expected_exit_date 由日历计算）。
- 错日：422 `{"status":"rejected","error":"settlement_date_mismatch","expected_exit_date":...,"gap":{...}}`，前提是缺口成功落库。
- 查询：`GET /api/v1/gaps?status=OPEN`（见 202）。

## 数据
- `ledger_events`：`event_type='SETTLEMENT'` 追加事件。
- `ingest_receipts`：结算回执幂等。
- `settlement_gaps`：`code, entry_date, expected_exit_date, received_price_date, reason, status='OPEN'`。
- 0002 新增部分唯一索引 `uq_settlement_gaps_open (code, entry_date, expected_exit_date, received_price_date) WHERE status='OPEN'`；重复错日提交不新增缺口。

## 校验
- `code`、`entry_date`、`price_date` 必填且日期合法；`exit_price > 0`。
- `trade_status` 非空时不得为未确认/非法状态。
- `expected_exit_date` 由日历 `NextTradingDay(entry_date)` 推导；显式传入时必须一致。
- `price_date != expected_exit_date` 返回 `ErrSettlementDateMismatch` 并附带 Gap，不写入成交事件。

## 失败处理
- 日历缺失/格式错误/参数非法：400 `invalid_settlement`（日历覆盖外由日历返回 `ErrCalendarMissing` 并包装为无效结算）。
- 错日：先保存缺口；无 DB 或 `SaveGap` 失败返回 503 `database_unavailable`（不假装已留缺口）；成功保存后返回 422。
- 重复错日：部分唯一索引 + `ON CONFLICT ... WHERE status='OPEN' DO NOTHING` 保证幂等留一条。
- 结算接受但无 DB：503。

## 验收
- 单测：`internal/settlement/settlement_test.go`（到期日计算、节假日、错日拒收、未确认拒绝）；`internal/api/server_test.go`（错日 422 留缺口、缺口保存失败 503、无 DB 503）。
- 集成测试（需 PG）：③ 错日两次 422，`settlement_gaps` 恰好 1 条；⑤ gaps 查询有数据。
- 本机 Box 无 PG，集成测试仅编译通过并在无 `TEST_DATABASE_URL` 时 skip。

## 变更记录
- 第一批：结算日期校验、缺口模型与保存。
- 第二批：错日保存失败改 503；`SaveGap`/`ApplyRepair` 增加部分唯一索引冲突忽略；新增缺口查询 API 与集成测试用例。
