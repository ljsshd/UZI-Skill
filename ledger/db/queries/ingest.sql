-- name: InsertIngestReceipt :execrows
INSERT INTO ingest_receipts (source, idempotency_key, content_hash, payload, status)
VALUES ($1, $2, $3, $4, 'ACCEPTED')
ON CONFLICT (source, idempotency_key) DO NOTHING;

-- name: GetIngestReceipt :one
SELECT id, source, idempotency_key, content_hash, payload, status, created_at
FROM ingest_receipts
WHERE source = $1 AND idempotency_key = $2;

-- name: InsertImportBatch :one
INSERT INTO import_batches (source, idempotency_key, content_hash, file_sha256, status, report)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING id;

-- name: InsertImportStagingRow :exec
INSERT INTO import_staging (batch_id, row_index, row_data, status)
VALUES ($1, $2, $3, $4)
ON CONFLICT (batch_id, row_index) DO NOTHING;
