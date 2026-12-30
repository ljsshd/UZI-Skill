-- name: InsertSettlementGap :exec
INSERT INTO settlement_gaps (code, entry_date, expected_exit_date, received_price_date, reason, status)
VALUES ($1, $2, $3, $4, $5, 'OPEN')
ON CONFLICT (code, entry_date, expected_exit_date, received_price_date) WHERE status = 'OPEN' DO NOTHING;

-- name: ListOpenSettlementGaps :many
SELECT id, code, entry_date, expected_exit_date, received_price_date, reason, status, created_at
FROM settlement_gaps
WHERE status = 'OPEN'
ORDER BY id ASC;

-- name: ListSettlementGaps :many
SELECT id, code, entry_date::text, expected_exit_date::text, received_price_date::text,
       reason, status, created_at
FROM settlement_gaps
WHERE ($1::text IS NULL OR status = $1::text)
ORDER BY id DESC
LIMIT $2;

-- name: InsertRepairRun :execrows
INSERT INTO repair_runs (plan_hash, mode, status, file_sha256, plan)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (plan_hash, mode) DO NOTHING;
