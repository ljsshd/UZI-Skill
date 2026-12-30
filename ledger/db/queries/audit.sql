-- name: InsertAuditRun :one
INSERT INTO audit_runs (file_sha256, calendar_id, report)
VALUES ($1, $2, $3)
RETURNING id;

-- name: InsertAuditFinding :exec
INSERT INTO audit_findings (audit_run_id, severity, finding_type, row_index, row_date, code, detail)
VALUES ($1, $2, $3, $4, $5, $6, $7);

-- name: ListAuditRuns :many
SELECT id, file_sha256, calendar_id, report, created_at
FROM audit_runs
ORDER BY id DESC
LIMIT $1;
