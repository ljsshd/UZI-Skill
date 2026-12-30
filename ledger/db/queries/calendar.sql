-- name: GetTradingCalendarDay :one
SELECT calendar_date, is_trading, note, created_at
FROM trading_calendar
WHERE calendar_date = $1;

-- name: ListTradingCalendarRange :many
SELECT calendar_date, is_trading, note, created_at
FROM trading_calendar
WHERE calendar_date BETWEEN $1 AND $2
ORDER BY calendar_date ASC;
