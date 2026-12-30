-- name: ListPositions :many
SELECT code, name, opened_date::text AS opened_date, quantity, avg_cost_cents, status,
       expected_exit_date::text AS expected_exit_date, calendar_id, entry_id, updated_at
FROM positions
WHERE ($1::text IS NULL OR status = $1::text)
ORDER BY id DESC
LIMIT $2;
