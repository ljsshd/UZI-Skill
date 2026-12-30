-- name: InsertLedgerEvent :execrows
INSERT INTO ledger_events
    (event_id, source, idempotency_key, event_type, aggregate_type, aggregate_id, content_hash, payload)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (source, idempotency_key) DO NOTHING;

-- name: GetLedgerEventsByAggregate :many
SELECT id, event_id, source, idempotency_key, event_type, aggregate_type, aggregate_id, content_hash, payload, occurred_at, created_at
FROM ledger_events
WHERE aggregate_type = $1 AND aggregate_id = $2
ORDER BY id ASC;
