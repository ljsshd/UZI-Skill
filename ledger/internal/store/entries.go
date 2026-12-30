package store

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"

	"ledger/internal/ledger"
	"ledger/internal/query"
)

const entrySelectColumns = `id, code, COALESCE(name, ''), entry_date::text, expected_exit_date::text,
	calendar_id, quantity, price_cents, amount_cents, status`

func scanEntry(row pgx.Row) (query.EntryRecord, error) {
	var rec query.EntryRecord
	var priceCents, amountCents int64
	if err := row.Scan(&rec.ID, &rec.Code, &rec.Name, &rec.EntryDate, &rec.ExpectedExitDate,
		&rec.CalendarID, &rec.Quantity, &priceCents, &amountCents, &rec.Status); err != nil {
		return rec, err
	}
	rec.Price = ledger.Money(priceCents).String()
	rec.Amount = ledger.Money(amountCents).String()
	return rec, nil
}

// ConfirmEntry atomically writes the ingest receipt, append-only
// ENTRY_CONFIRMED event, trade_entries row and positions projection row.
// It returns replayed=true with the original entry for same-key/same-content
// retries, and ledger.ErrIdempotencyConflict for same-key/different-content.
func (s *Store) ConfirmEntry(ctx context.Context, in query.EntryInput) (query.EntryRecord, bool, error) {
	if s == nil || s.pool == nil {
		return query.EntryRecord{}, false, fmt.Errorf("database unavailable")
	}
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return query.EntryRecord{}, false, err
	}
	defer tx.Rollback(ctx)

	payload, err := json.Marshal(map[string]any{
		"source":             in.Source,
		"idempotency_key":    in.IdempotencyKey,
		"code":               in.Code,
		"name":               in.Name,
		"entry_date":         in.EntryDate,
		"expected_exit_date": in.ExpectedExitDate,
		"calendar_id":        in.CalendarID,
		"quantity":           in.Quantity,
		"price":              in.Price.String(),
		"amount":             in.Amount.String(),
		"status":             "CONFIRMED",
	})
	if err != nil {
		return query.EntryRecord{}, false, err
	}
	inserted, err := insertReceipt(ctx, tx, in.Source, in.IdempotencyKey, in.ContentHash, payload)
	if err != nil {
		return query.EntryRecord{}, false, err
	}
	if !inserted {
		var existing string
		if err := tx.QueryRow(ctx,
			`SELECT content_hash FROM ingest_receipts WHERE source = $1 AND idempotency_key = $2`,
			in.Source, in.IdempotencyKey,
		).Scan(&existing); err != nil {
			return query.EntryRecord{}, false, err
		}
		if existing != in.ContentHash {
			return query.EntryRecord{}, false, fmt.Errorf("%w: source=%s key=%s", ledger.ErrIdempotencyConflict, in.Source, in.IdempotencyKey)
		}
		rec, err := scanEntry(tx.QueryRow(ctx,
			`SELECT `+entrySelectColumns+` FROM trade_entries WHERE source = $1 AND idempotency_key = $2`,
			in.Source, in.IdempotencyKey,
		))
		if err != nil {
			return query.EntryRecord{}, false, err
		}
		return rec, true, nil
	}

	eventID := fmt.Sprintf("entry-%s-%s", in.Source, in.IdempotencyKey)
	if _, err := tx.Exec(ctx,
		`INSERT INTO ledger_events
		 (event_id, source, idempotency_key, event_type, aggregate_type, aggregate_id, content_hash, payload)
		 VALUES ($1, $2, $3, 'ENTRY_CONFIRMED', 'position', $4, $5, $6)`,
		eventID, in.Source, in.IdempotencyKey, in.Code, in.ContentHash, payload,
	); err != nil {
		return query.EntryRecord{}, false, err
	}

	var id int64
	var createdAt time.Time
	if err := tx.QueryRow(ctx,
		`INSERT INTO trade_entries
		 (source, idempotency_key, code, name, entry_date, expected_exit_date, calendar_id,
		  quantity, price_cents, amount_cents, status)
		 VALUES ($1, $2, $3, NULLIF($4, ''), $5::date, $6::date, $7, $8, $9, $10, 'CONFIRMED')
		 RETURNING id, created_at`,
		in.Source, in.IdempotencyKey, in.Code, in.Name, in.EntryDate, in.ExpectedExitDate, in.CalendarID,
		in.Quantity, int64(in.Price), int64(in.Amount),
	).Scan(&id, &createdAt); err != nil {
		return query.EntryRecord{}, false, err
	}

	if _, err := tx.Exec(ctx,
		`INSERT INTO positions
		 (code, name, opened_date, quantity, avg_cost_cents, status, entry_id,
		  expected_exit_date, calendar_id, updated_at)
		 VALUES ($1, NULLIF($2, ''), $3::date, $4, $5, 'CONFIRMED', $6, $7::date, $8, now())`,
		in.Code, in.Name, in.EntryDate, in.Quantity, int64(in.Price), id, in.ExpectedExitDate, in.CalendarID,
	); err != nil {
		return query.EntryRecord{}, false, err
	}

	if err := tx.Commit(ctx); err != nil {
		return query.EntryRecord{}, false, err
	}
	return query.EntryRecord{
		ID:               id,
		Code:             in.Code,
		Name:             in.Name,
		EntryDate:        in.EntryDate,
		ExpectedExitDate: in.ExpectedExitDate,
		CalendarID:       in.CalendarID,
		Quantity:         in.Quantity,
		Price:            in.Price.String(),
		Amount:           in.Amount.String(),
		Status:           "CONFIRMED",
	}, false, nil
}
