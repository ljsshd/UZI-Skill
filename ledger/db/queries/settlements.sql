-- name: InsertSettlementGap :exec
INSERT INTO settlement_gaps (code, entry_date, expected_exit_date, received_price_date, reason, status)
VALUES ($1, $2, $3, $4, $5, 'OPEN');

-- name: ListOpenSettlementGaps :many
SELECT id, code, entry_date, expected_exit_date, received_price_date, reason, status, created_at
FROM settlement_gaps
WHERE status = 'OPEN'
ORDER BY id ASC;

-- name: InsertRepairRun :execrows
INSERT INTO repair_runs (plan_hash, mode, status, file_sha256, plan)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (plan_hash, mode) DO NOTHING;
