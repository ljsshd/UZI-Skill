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

-- name: ListCandidatesFiltered :many
SELECT candidate_date::text AS date, code, name, score::text AS score, coverage::text AS coverage,
       band, buy_price_cents, stop_cents, target_cents, source, created_at
FROM daily_candidates
WHERE ($1::date IS NULL OR candidate_date = $1::date)
  AND ($2::text IS NULL OR band = $2::text)
ORDER BY candidate_date DESC, code ASC
LIMIT $3;
