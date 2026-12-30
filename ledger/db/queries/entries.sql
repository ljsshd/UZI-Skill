-- name: InsertTradeEntry :one
INSERT INTO trade_entries
    (source, idempotency_key, code, name, entry_date, expected_exit_date, calendar_id,
     quantity, price_cents, amount_cents, status)
VALUES ($1, $2, $3, NULLIF($4, ''), $5::date, $6::date, $7, $8, $9, $10, 'CONFIRMED')
RETURNING id, created_at;

-- name: GetTradeEntryByKey :one
SELECT id, code, COALESCE(name, ''), entry_date::text, expected_exit_date::text,
       calendar_id, quantity, price_cents, amount_cents, status
FROM trade_entries
WHERE source = $1 AND idempotency_key = $2;

-- name: InsertPositionFromEntry :exec
INSERT INTO positions
    (code, name, opened_date, quantity, avg_cost_cents, status, entry_id,
     expected_exit_date, calendar_id, updated_at)
VALUES ($1, NULLIF($2, ''), $3::date, $4, $5, 'CONFIRMED', $6, $7::date, $8, now());
