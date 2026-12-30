# 105 金额与十进制

## 目的 / 非目标
- 目的：全系统金额/分数禁止 float64；金额用整数分 `ledger.Money`（int64），JSON 输出一律十进制字符串；只读分数/覆盖率用精确十进制字符串 `ledger.Decimal`。
- 非目标：不实现多币种/汇率；不做任意精度超过 int64 分的金额运算（溢出显式拒绝）。

## 接口
- `ledger.ParseMoney(string) (Money, error)`：严格十进制字符串，最多 2 位小数。
- `Money.String()`：固定两位小数（如 `"18.10"`、`"5430.00"`）。
- `Money.MarshalJSON` 输出字符串；`UnmarshalJSON` 按文本解析（不经过 float64）。
- `Decimal` 校验数字文本，`MarshalJSON` 空值输出 `null`。
- 查询 API 中金额/BIGINT 分转字符串，NUMERIC 列表用 `::text` 转字符串，NULL 保持 `null`。

## 数据
- 数据库金额列统一 `*_cents BIGINT`：`daily_candidates.buy_price_cents/stop_cents/target_cents`、`positions.avg_cost_cents`、`trade_entries.price_cents/amount_cents`。
- `score`/`coverage` 为 PostgreSQL `NUMERIC`。
- 成交金额 `amount_cents = quantity * price_cents`，使用 int64 计算并检查溢出。

## 校验
- 拒绝空、多小数点、超过 2 位小数、非数字字符、指数形式。
- 负金额在候选/成交/结算校验中拒绝（候选负价拒绝；成交 price>0；结算 exit_price>0）。
- 成交确认 `quantity > 0` 且 `quantity > MaxInt64/priceCents` 返回 400 `amount_overflow`。

## 失败处理
- 解析失败：400 `invalid_json`/`invalid_price`/`invalid_settlement` 等，不写库。
- 溢出：400 `amount_overflow`，不写库。
- 查询无 DB/DB 错误：503 `database_unavailable`。

## 验收
- 单测：`internal/ledger/ledger_test.go`（解析、序列化、非法输入）；`internal/api/server_test.go`（成交金额 `"5430.00"`、溢出 400、查询金额为字符串）。
- 集成测试（需 PG）：⑤ candidates 返回 `"buy_price":"18.10"`，positions 返回 `"avg_cost":"18.10"`。
- `grep -R float64` 仅测试/JSON 通用 map 断言或标准库无关；业务金额路径无 float64。

## 变更记录
- 第一批：`Money`、`Decimal`、金额整数分与解析单测。
- 第二批：新增成交金额计算与溢出校验；查询 API 统一输出十进制字符串；新增 `amount_cents`/`price_cents` 迁移列。
