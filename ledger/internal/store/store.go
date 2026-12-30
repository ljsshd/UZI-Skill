package store

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"ledger/internal/calendar"
	"ledger/internal/ingest"
	"ledger/internal/ledger"
	"ledger/internal/settlement"
)

// Store is the PostgreSQL-backed persistence layer (pgx). No DB is simulated:
// callers must handle nil/unavailable stores as 503 or explicit errors.
type Store struct {
	pool *pgxpool.Pool
}

func Open(ctx context.Context, dsn string) (*Store, error) {
	if strings.TrimSpace(dsn) == "" {
		return nil, fmt.Errorf("DATABASE_URL is empty")
	}
	cfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		return nil, fmt.Errorf("parse DATABASE_URL: %w", err)
	}
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		return nil, fmt.Errorf("connect database: %w", err)
	}
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("ping database: %w", err)
	}
	return &Store{pool: pool}, nil
}

func (s *Store) Close() {
	if s != nil && s.pool != nil {
		s.pool.Close()
	}
}

func (s *Store) Ping(ctx context.Context) error {
	if s == nil || s.pool == nil {
		return fmt.Errorf("database unavailable")
	}
	return s.pool.Ping(ctx)
}

// FindReceipt looks up an idempotency receipt. found=false when key is new.
func (s *Store) FindReceipt(ctx context.Context, source, key string) (string, bool, error) {
	if s == nil || s.pool == nil {
		return "", false, fmt.Errorf("database unavailable")
	}
	var contentHash string
	err := s.pool.QueryRow(ctx,
		`SELECT content_hash FROM ingest_receipts WHERE source = $1 AND idempotency_key = $2`,
		source, key,
	).Scan(&contentHash)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", false, nil
	}
	if err != nil {
		return "", false, err
	}
	return contentHash, true, nil
}

// SaveCandidates atomically records the receipt, batch, and daily candidates.
func (s *Store) SaveCandidates(ctx context.Context, source, key, contentHash string, cands []ledger.Candidate) error {
	if s == nil || s.pool == nil {
		return fmt.Errorf("database unavailable")
	}
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback(ctx)

	payload, err := json.Marshal(cands)
	if err != nil {
		return err
	}
	inserted, err := insertReceipt(ctx, tx, source, key, contentHash, payload)
	if err != nil {
		return err
	}
	if !inserted {
		// Race/duplicate: verify existing content hash.
		var existing string
		if err := tx.QueryRow(ctx,
			`SELECT content_hash FROM ingest_receipts WHERE source = $1 AND idempotency_key = $2`,
			source, key,
		).Scan(&existing); err != nil {
			return err
		}
		if existing != contentHash {
			return fmt.Errorf("%w: source=%s key=%s", ledger.ErrIdempotencyConflict, source, key)
		}
		return tx.Commit(ctx)
	}
	report, _ := json.Marshal(map[string]any{"candidate_count": len(cands)})
	if _, err := tx.Exec(ctx,
		`INSERT INTO import_batches (source, idempotency_key, content_hash, status, report)
		 VALUES ($1, $2, $3, 'ACCEPTED', $4)`,
		source, key, contentHash, report,
	); err != nil {
		return err
	}
	for _, c := range cands {
		day, err := time.Parse(calendar.DateLayout, c.Date)
		if err != nil {
			return err
		}
		if _, err := tx.Exec(ctx,
			`INSERT INTO daily_candidates
			 (candidate_date, code, name, score, coverage, band, buy_price_cents, stop_cents, target_cents, source)
			 VALUES ($1, $2, $3, $4::numeric, $5::numeric, $6, $7, $8, $9, $10)
			 ON CONFLICT (candidate_date, code) DO NOTHING`,
			day, c.Code, c.Name, decimalText(c.Score), decimalText(c.Coverage), c.Band,
			int64(c.BuyPrice), int64(c.Stop), int64(c.Target), source,
		); err != nil {
			return err
		}
	}
	return tx.Commit(ctx)
}

func decimalText(d ledger.Decimal) string {
	if string(d) == "" {
		return "0"
	}
	return string(d)
}

func insertReceipt(ctx context.Context, tx pgx.Tx, source, key, contentHash string, payload []byte) (bool, error) {
	tag, err := tx.Exec(ctx,
		`INSERT INTO ingest_receipts (source, idempotency_key, content_hash, payload, status)
		 VALUES ($1, $2, $3, $4, 'ACCEPTED')
		 ON CONFLICT (source, idempotency_key) DO NOTHING`,
		source, key, contentHash, payload,
	)
	if err != nil {
		return false, err
	}
	return tag.RowsAffected() > 0, nil
}

// SaveSettlement records an accepted settlement submission as an append-only event.
func (s *Store) SaveSettlement(ctx context.Context, source, key, contentHash string, req settlement.Request) error {
	if s == nil || s.pool == nil {
		return fmt.Errorf("database unavailable")
	}
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback(ctx)
	payload, err := json.Marshal(req)
	if err != nil {
		return err
	}
	inserted, err := insertReceipt(ctx, tx, source, key, contentHash, payload)
	if err != nil {
		return err
	}
	if !inserted {
		var existing string
		if err := tx.QueryRow(ctx,
			`SELECT content_hash FROM ingest_receipts WHERE source = $1 AND idempotency_key = $2`,
			source, key,
		).Scan(&existing); err != nil {
			return err
		}
		if existing != contentHash {
			return fmt.Errorf("%w: source=%s key=%s", ledger.ErrIdempotencyConflict, source, key)
		}
		return tx.Commit(ctx)
	}
	eventID := fmt.Sprintf("evt-%s-%s", source, key)
	if _, err := tx.Exec(ctx,
		`INSERT INTO ledger_events
		 (event_id, source, idempotency_key, event_type, aggregate_type, aggregate_id, content_hash, payload)
		 VALUES ($1, $2, $3, 'SETTLEMENT', 'position', $4, $5, $6)
		 ON CONFLICT (source, idempotency_key) DO NOTHING`,
		eventID, source, key, req.Code, contentHash, payload,
	); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

// SaveGap records a rejected settlement mismatch into settlement_gaps.
func (s *Store) SaveGap(ctx context.Context, gap settlement.Gap) error {
	if s == nil || s.pool == nil {
		return fmt.Errorf("database unavailable")
	}
	entry, err := time.Parse(calendar.DateLayout, gap.EntryDate)
	if err != nil {
		return err
	}
	expected, err := time.Parse(calendar.DateLayout, gap.ExpectedExitDate)
	if err != nil {
		return err
	}
	received, err := time.Parse(calendar.DateLayout, gap.ReceivedPriceDate)
	if err != nil {
		return err
	}
	_, err = s.pool.Exec(ctx,
		`INSERT INTO settlement_gaps
		 (code, entry_date, expected_exit_date, received_price_date, reason, status)
		 VALUES ($1, $2, $3, $4, $5, 'OPEN')
		 ON CONFLICT (code, entry_date, expected_exit_date, received_price_date) WHERE status = 'OPEN' DO NOTHING`,
		gap.Code, entry, expected, received, gap.Reason,
	)
	return err
}

// ApplyRepair writes append-only VOID_SETTLEMENT events plus gap rows. It is
// idempotent per plan_hash/row_index via UNIQUE(source, idempotency_key).
func (s *Store) ApplyRepair(ctx context.Context, plan *ingest.Plan) (int, error) {
	if s == nil || s.pool == nil {
		return 0, fmt.Errorf("database unavailable")
	}
	if err := ingest.VerifyPlan(plan); err != nil {
		return 0, err
	}
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback(ctx)
	planJSON, err := json.Marshal(plan)
	if err != nil {
		return 0, err
	}
	if _, err := tx.Exec(ctx,
		`INSERT INTO repair_runs (plan_hash, mode, status, file_sha256, plan)
		 VALUES ($1, 'APPLY', 'APPLIED', $2, $3)
		 ON CONFLICT (plan_hash, mode) DO NOTHING`,
		plan.PlanHash, plan.FileSHA256, planJSON,
	); err != nil {
		return 0, err
	}
	applied := 0
	for _, item := range plan.Items {
		key := fmt.Sprintf("repair:%s:%d", plan.PlanHash, item.RowIndex)
		payload, err := json.Marshal(map[string]any{
			"event":              "VOID_SETTLEMENT",
			"plan_hash":          plan.PlanHash,
			"row_index":          item.RowIndex,
			"date":               item.Date,
			"code":               item.Code,
			"expected_next_date": item.ExpectedNextDate,
			"observed_next_date": item.ObservedNextDate,
			"keep_gap":           item.KeepGap,
			"note":               "append-only void; no replacement price guessed",
		})
		if err != nil {
			return 0, err
		}
		contentHash := ledger.HashBytes(payload)
		eventID := fmt.Sprintf("repair-%s-%d", plan.PlanHash[:12], item.RowIndex)
		tag, err := tx.Exec(ctx,
			`INSERT INTO ledger_events
			 (event_id, source, idempotency_key, event_type, aggregate_type, aggregate_id, content_hash, payload)
			 VALUES ($1, 'repair', $2, 'VOID_SETTLEMENT', 'settlement', $3, $4, $5)
			 ON CONFLICT (source, idempotency_key) DO NOTHING`,
			eventID, key, item.Code, contentHash, payload,
		)
		if err != nil {
			return 0, err
		}
		applied += int(tag.RowsAffected())
		if _, err := tx.Exec(ctx,
			`INSERT INTO settlement_gaps
			 (code, entry_date, expected_exit_date, received_price_date, reason, status)
			 VALUES ($1, $2, $3, $4, $5, 'OPEN')
			 ON CONFLICT (code, entry_date, expected_exit_date, received_price_date) WHERE status = 'OPEN' DO NOTHING`,
			item.Gap.Code, item.Date, item.ExpectedNextDate, item.ObservedNextDate, item.Gap.Reason,
		); err != nil {
			return 0, err
		}
	}
	if err := tx.Commit(ctx); err != nil {
		return 0, err
	}
	return applied, nil
}

// RollbackRepair appends compensating correction placeholder events; it never
// deletes or mutates existing events.
func (s *Store) RollbackRepair(ctx context.Context, plan *ingest.Plan) (int, error) {
	if s == nil || s.pool == nil {
		return 0, fmt.Errorf("database unavailable")
	}
	if err := ingest.VerifyPlan(plan); err != nil {
		return 0, err
	}
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback(ctx)
	planJSON, err := json.Marshal(plan)
	if err != nil {
		return 0, err
	}
	if _, err := tx.Exec(ctx,
		`INSERT INTO repair_runs (plan_hash, mode, status, file_sha256, plan)
		 VALUES ($1, 'ROLLBACK', 'APPLIED', $2, $3)
		 ON CONFLICT (plan_hash, mode) DO NOTHING`,
		plan.PlanHash, plan.FileSHA256, planJSON,
	); err != nil {
		return 0, err
	}
	applied := 0
	for _, item := range plan.Items {
		key := fmt.Sprintf("rollback:%s:%d", plan.PlanHash, item.RowIndex)
		payload, err := json.Marshal(map[string]any{
			"event":     "CORRECTION",
			"plan_hash": plan.PlanHash,
			"row_index": item.RowIndex,
			"code":      item.Code,
			"note":      "compensation placeholder: reverses prior VOID_SETTLEMENT effect by append-only correction; no deletion, no guessed price",
		})
		if err != nil {
			return 0, err
		}
		contentHash := ledger.HashBytes(payload)
		eventID := fmt.Sprintf("rollback-%s-%d", plan.PlanHash[:12], item.RowIndex)
		tag, err := tx.Exec(ctx,
			`INSERT INTO ledger_events
			 (event_id, source, idempotency_key, event_type, aggregate_type, aggregate_id, content_hash, payload)
			 VALUES ($1, 'repair', $2, 'CORRECTION', 'settlement', $3, $4, $5)
			 ON CONFLICT (source, idempotency_key) DO NOTHING`,
			eventID, key, item.Code, contentHash, payload,
		)
		if err != nil {
			return 0, err
		}
		applied += int(tag.RowsAffected())
	}
	if err := tx.Commit(ctx); err != nil {
		return 0, err
	}
	return applied, nil
}
