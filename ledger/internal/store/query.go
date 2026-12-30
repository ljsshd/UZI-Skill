package store

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"ledger/internal/ledger"
	"ledger/internal/query"
)

// ValidSchemaName restricts schema names accepted by OpenWithSchema to a safe
// identifier subset (used by tests for isolated schemas).
func validSchemaName(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' {
			continue
		}
		return false
	}
	return true
}

// OpenWithSchema opens a store whose connections use the given PostgreSQL
// search_path schema. Production uses Open unchanged.
func OpenWithSchema(ctx context.Context, dsn, schema string) (*Store, error) {
	schema = strings.TrimSpace(schema)
	if !validSchemaName(schema) {
		return nil, fmt.Errorf("invalid schema name %q", schema)
	}
	if strings.TrimSpace(dsn) == "" {
		return nil, fmt.Errorf("DATABASE_URL is empty")
	}
	cfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		return nil, fmt.Errorf("parse DATABASE_URL: %w", err)
	}
	cfg.ConnConfig.RuntimeParams["search_path"] = schema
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

// SchemaVersion returns the highest applied goose version_id in the current
// search_path, or 0 when goose_db_version does not exist yet.
func (s *Store) SchemaVersion(ctx context.Context) (int, error) {
	if s == nil || s.pool == nil {
		return 0, fmt.Errorf("database unavailable")
	}
	var table *string
	if err := s.pool.QueryRow(ctx, `SELECT to_regclass('goose_db_version')::text`).Scan(&table); err != nil {
		return 0, err
	}
	if table == nil {
		return 0, nil
	}
	var version int
	if err := s.pool.QueryRow(ctx,
		`SELECT COALESCE(MAX(version_id), 0) FROM goose_db_version WHERE is_applied = true`,
	).Scan(&version); err != nil {
		return 0, err
	}
	return version, nil
}

func rfc3339(t time.Time) string { return t.UTC().Format(time.RFC3339) }

func moneyPtrToString(cents *int64) *string {
	if cents == nil {
		return nil
	}
	s := ledger.Money(*cents).String()
	return &s
}

// Dashboard aggregates counts for the read-only dashboard endpoint.
func (s *Store) Dashboard(ctx context.Context) (query.Dashboard, error) {
	var d query.Dashboard
	d.CandidatesByBand = make(map[string]int64)
	d.RecentEvents = make([]query.RecentEvent, 0)
	if s == nil || s.pool == nil {
		return d, fmt.Errorf("database unavailable")
	}
	if err := s.pool.QueryRow(ctx, `SELECT count(*) FROM daily_candidates`).Scan(&d.CandidatesTotal); err != nil {
		return d, err
	}
	rows, err := s.pool.Query(ctx,
		`SELECT COALESCE(NULLIF(TRIM(band), ''), 'unknown') AS band, count(*)
		 FROM daily_candidates GROUP BY 1 ORDER BY 1`)
	if err != nil {
		return d, err
	}
	for rows.Next() {
		var band string
		var n int64
		if err := rows.Scan(&band, &n); err != nil {
			rows.Close()
			return d, err
		}
		d.CandidatesByBand[band] = n
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return d, err
	}
	rows.Close()

	if err := s.pool.QueryRow(ctx,
		`SELECT count(*) FILTER (WHERE status = 'OPEN'), count(*) FROM settlement_gaps`,
	).Scan(&d.GapsOpen, &d.GapsTotal); err != nil {
		return d, err
	}
	if err := s.pool.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&d.PositionsTotal); err != nil {
		return d, err
	}

	eventRows, err := s.pool.Query(ctx,
		`SELECT id, event_id, event_type, source, aggregate_type, aggregate_id, created_at
		 FROM ledger_events ORDER BY id DESC LIMIT 10`)
	if err != nil {
		return d, err
	}
	defer eventRows.Close()
	for eventRows.Next() {
		var e query.RecentEvent
		var createdAt time.Time
		if err := eventRows.Scan(&e.ID, &e.EventID, &e.EventType, &e.Source, &e.AggregateType, &e.AggregateID, &createdAt); err != nil {
			return d, err
		}
		e.CreatedAt = rfc3339(createdAt)
		d.RecentEvents = append(d.RecentEvents, e)
	}
	if err := eventRows.Err(); err != nil {
		return d, err
	}
	return d, nil
}

// ListCandidates returns filtered daily candidates ordered candidate_date DESC, code ASC.
func (s *Store) ListCandidates(ctx context.Context, date, band string, limit int) ([]query.CandidateRow, error) {
	out := make([]query.CandidateRow, 0)
	if s == nil || s.pool == nil {
		return out, fmt.Errorf("database unavailable")
	}
	var where []string
	var args []any
	add := func(cond string, val any) {
		args = append(args, val)
		where = append(where, fmt.Sprintf(cond, len(args)))
	}
	if date != "" {
		add("candidate_date = $%d::date", date)
	}
	if band != "" {
		add("band = $%d", band)
	}
	q := `SELECT candidate_date::text, code, name, score::text, coverage::text, band,
	             buy_price_cents, stop_cents, target_cents, source, created_at
	      FROM daily_candidates`
	if len(where) > 0 {
		q += " WHERE " + strings.Join(where, " AND ")
	}
	args = append(args, limit)
	q += fmt.Sprintf(" ORDER BY candidate_date DESC, code ASC LIMIT $%d", len(args))
	rows, err := s.pool.Query(ctx, q, args...)
	if err != nil {
		return out, err
	}
	defer rows.Close()
	for rows.Next() {
		var r query.CandidateRow
		var buy, stop, target *int64
		var createdAt time.Time
		if err := rows.Scan(&r.Date, &r.Code, &r.Name, &r.Score, &r.Coverage, &r.Band,
			&buy, &stop, &target, &r.Source, &createdAt); err != nil {
			return out, err
		}
		r.BuyPrice = moneyPtrToString(buy)
		r.Stop = moneyPtrToString(stop)
		r.Target = moneyPtrToString(target)
		r.CreatedAt = rfc3339(createdAt)
		out = append(out, r)
	}
	return out, rows.Err()
}

// ListPositions returns positions ordered id DESC.
func (s *Store) ListPositions(ctx context.Context, status string, limit int) ([]query.PositionRow, error) {
	out := make([]query.PositionRow, 0)
	if s == nil || s.pool == nil {
		return out, fmt.Errorf("database unavailable")
	}
	var where []string
	var args []any
	if status != "" {
		args = append(args, status)
		where = append(where, fmt.Sprintf("status = $%d", len(args)))
	}
	q := `SELECT code, name, opened_date::text, quantity, avg_cost_cents, status,
	             expected_exit_date::text, calendar_id, entry_id, updated_at
	      FROM positions`
	if len(where) > 0 {
		q += " WHERE " + strings.Join(where, " AND ")
	}
	args = append(args, limit)
	q += fmt.Sprintf(" ORDER BY id DESC LIMIT $%d", len(args))
	rows, err := s.pool.Query(ctx, q, args...)
	if err != nil {
		return out, err
	}
	defer rows.Close()
	for rows.Next() {
		var r query.PositionRow
		var avgCost int64
		var updatedAt time.Time
		if err := rows.Scan(&r.Code, &r.Name, &r.OpenedDate, &r.Quantity, &avgCost, &r.Status,
			&r.ExpectedExitDate, &r.CalendarID, &r.EntryID, &updatedAt); err != nil {
			return out, err
		}
		r.AvgCost = ledger.Money(avgCost).String()
		r.UpdatedAt = rfc3339(updatedAt)
		out = append(out, r)
	}
	return out, rows.Err()
}

// ListGaps returns settlement gaps ordered id DESC.
func (s *Store) ListGaps(ctx context.Context, status string, limit int) ([]query.GapRow, error) {
	out := make([]query.GapRow, 0)
	if s == nil || s.pool == nil {
		return out, fmt.Errorf("database unavailable")
	}
	var where []string
	var args []any
	if status != "" {
		args = append(args, status)
		where = append(where, fmt.Sprintf("status = $%d", len(args)))
	}
	q := `SELECT id, code, entry_date::text, expected_exit_date::text, received_price_date::text,
	             reason, status, created_at
	      FROM settlement_gaps`
	if len(where) > 0 {
		q += " WHERE " + strings.Join(where, " AND ")
	}
	args = append(args, limit)
	q += fmt.Sprintf(" ORDER BY id DESC LIMIT $%d", len(args))
	rows, err := s.pool.Query(ctx, q, args...)
	if err != nil {
		return out, err
	}
	defer rows.Close()
	for rows.Next() {
		var r query.GapRow
		var createdAt time.Time
		if err := rows.Scan(&r.ID, &r.Code, &r.EntryDate, &r.ExpectedExitDate, &r.ReceivedPriceDate,
			&r.Reason, &r.Status, &createdAt); err != nil {
			return out, err
		}
		r.CreatedAt = rfc3339(createdAt)
		out = append(out, r)
	}
	return out, rows.Err()
}

// ListAudits returns audit_runs ordered id DESC. No write path exists yet.
func (s *Store) ListAudits(ctx context.Context, limit int) ([]query.AuditRow, error) {
	out := make([]query.AuditRow, 0)
	if s == nil || s.pool == nil {
		return out, fmt.Errorf("database unavailable")
	}
	rows, err := s.pool.Query(ctx,
		`SELECT id, file_sha256, calendar_id, report, created_at
		 FROM audit_runs ORDER BY id DESC LIMIT $1`, limit)
	if err != nil {
		return out, err
	}
	defer rows.Close()
	for rows.Next() {
		var r query.AuditRow
		var report []byte
		var createdAt time.Time
		if err := rows.Scan(&r.ID, &r.FileSHA256, &r.CalendarID, &report, &createdAt); err != nil {
			return out, err
		}
		r.Report = json.RawMessage(report)
		r.CreatedAt = rfc3339(createdAt)
		out = append(out, r)
	}
	return out, rows.Err()
}

// ensure pgx import stays used for scan helper in entries.go package.
var _ = pgx.ErrNoRows
