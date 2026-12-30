-- name: InsertDailyCandidate :exec
INSERT INTO daily_candidates
    (candidate_date, code, name, score, coverage, band, buy_price_cents, stop_cents, target_cents, source)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
ON CONFLICT (candidate_date, code) DO NOTHING;

-- name: ListDailyCandidates :many
SELECT id, candidate_date, code, name, score, coverage, band, buy_price_cents, stop_cents, target_cents, source, created_at
FROM daily_candidates
WHERE candidate_date = $1
ORDER BY id ASC;
