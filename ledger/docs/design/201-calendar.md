# 201 交易日历全量内置

## 目的 / 非目标
- 目的：将 1990-12-19..2027-12-31 共 9040 个交易日作为显式集合嵌入 Go 二进制，避免按工作日猜测休市；覆盖外/下一交易日超界返回 `ErrCalendarMissing`；启动校验数据与元数据一致，不一致 panic。
- 非目标：不运行时联网更新日历；不自动生成新年度日历；不改变 `ledgerctl --calendar` 的文件日历（holidays/extra_open）兼容行为。

## 接口
- `calendar.Builtin() *Calendar`：返回内置全量日历。
- `calendar.BuiltinMetadata() Metadata`：字段 `id`（`builtin-1990-2027`）、`version`（`v1`）、`source`、`coverage_start`、`coverage_end`、`trading_day_count`（9040）、`csv_sha256`、`generated_from`。
- `(*Calendar).IsTradingDay(date) (bool, error)`：集合判定；覆盖外 `ErrCalendarMissing`。
- `(*Calendar).NextTradingDay(date) (string, error)`：严格在 date 之后的集合内下一交易日；覆盖外或超出 `coverage_end` 返回 `ErrCalendarMissing`。
- 保留 `calendar.New(spec)` / `calendar.LoadFile(path)` 旧规格与行为。
- 数据生成脚本：`python3 scripts/gen_calendar.py <calendar.json> <output_dir>`（仅标准库；校验格式/排序/去重后写 CSV + metadata，sha256 为 CSV 字节哈希）。

## 数据
- `internal/calendar/data/trading_days.csv`：每行一个 `YYYY-MM-DD`，9040 行，严格递增，sha256 `5592b553198a756090b2c8a7cbec118d201906e99b29a2f8ffb2b8a67916a3b4`。
- `internal/calendar/data/metadata.json`：id/version/source/coverage/count/csv_sha256/generated_from。
- `go:embed` 将 CSV 与 metadata 编译进二进制；`init` 校验 sha256、行数、覆盖端点、格式、严格递增、去重，任何不一致 panic。

## 校验
- 已知校验点：2026-09-30 → 2026-10-08；2026-10-01..07 全休；2027-02-04 → 2027-02-15；2027-02-05..14 全休；2026-12-31 → 2027-01-04；2025-12-31 → 2026-01-05；2026-12-25 → 2026-12-28；1990-12-19 为交易日；1990-12-18、2028-01-03、2027-12-31 的下一交易日均报 `ErrCalendarMissing`。
- metadata `trading_day_count=9040` 且 `csv_sha256` 与嵌入 CSV 一致。

## 失败处理
- 覆盖外/无下一交易日：返回包装 `ErrCalendarMissing` 的错误，不按工作日猜测。
- 非法日期字符串：返回解析错误。
- 嵌入数据与 metadata 不一致：启动 panic（编程/打包错误，宁崩不猜）。
- 结算/成交确认中覆盖外分别映射为 400/422 错误码（见 103/203）。

## 验收
- 单测：`internal/calendar/calendar_test.go` 覆盖上述全部日期、边界与 metadata sha256/count 校验；旧文件日历 extra_open 测试保持通过。
- 集成/CLI：`go run ./cmd/ledgerctl import audit --file testdata/sample_ledger.json` 的 `calendar_id` 为 `builtin-1990-2027`，污染判定不变。

## 变更记录
- 第一批：工作日+holidays 规则日历（2026-2027）。
- 第二批：改为 go:embed 全量 9040 交易日集合与 metadata 启动校验；保旧 `New`/`LoadFile`；更新测试期望。
