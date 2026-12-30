-- name: DashboardCandidatesCount :one
SELECT count(*) FROM daily_candidates;

-- name: DashboardCandidatesByBand :many
SELECT COALESCE(NULLIF(TRIM(band), ''), 'unknown') AS band, count(*) AS count
FROM daily_candidates
GROUP BY 1
ORDER BY 1;

-- name: DashboardGapCounts :one
SELECT count(*) FILTER (WHERE status = 'OPEN') AS gaps_open, count(*) AS gaps_total
FROM settlement_gaps;

-- name: DashboardPositionsCount :one
SELECT count(*) FROM positions;

-- name: DashboardRecentEvents :many
SELECT id, event_id, event_type, source, aggregate_type, aggregate_id, created_at
FROM ledger_events
ORDER BY id DESC
LIMIT 10;
