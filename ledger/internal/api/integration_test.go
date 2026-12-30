//go:build integration

package api

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"

	"ledger/db"
	"ledger/internal/calendar"
	"ledger/internal/config"
	"ledger/internal/store"
)

func splitGooseUpStatements(sql string) []string {
	if i := strings.Index(sql, "-- +goose Up"); i >= 0 {
		sql = sql[i+len("-- +goose Up"):]
	}
	if i := strings.Index(sql, "-- +goose Down"); i >= 0 {
		sql = sql[:i]
	}
	var stmts []string
	var buf []string
	inBlock := false
	flush := func() {
		s := strings.TrimSpace(strings.Join(buf, "\n"))
		if s != "" {
			stmts = append(stmts, s)
		}
		buf = nil
	}
	for _, line := range strings.Split(sql, "\n") {
		tr := strings.TrimSpace(line)
		switch tr {
		case "-- +goose StatementBegin":
			flush()
			inBlock = true
			continue
		case "-- +goose StatementEnd":
			if inBlock {
				flush()
				inBlock = false
			}
			continue
		}
		if !inBlock && tr == "" {
			continue
		}
		buf = append(buf, line)
		if !inBlock && strings.HasSuffix(tr, ";") {
			flush()
		}
	}
	flush()
	return stmts
}

func applyMigrationsToSchema(ctx context.Context, conn *pgx.Conn) error {
	if _, err := conn.Exec(ctx, `
		CREATE TABLE goose_db_version (
			id SERIAL PRIMARY KEY,
			version_id BIGINT NOT NULL,
			is_applied BOOLEAN NOT NULL,
			tstamp TIMESTAMP DEFAULT now()
		)`); err != nil {
		return err
	}
	files, err := db.MigrationFiles()
	if err != nil {
		return err
	}
	for _, f := range files {
		raw, err := db.MigrationSQL(f)
		if err != nil {
			return err
		}
		for _, stmt := range splitGooseUpStatements(string(raw)) {
			if _, err := conn.Exec(ctx, stmt, pgx.QueryExecModeSimpleProtocol); err != nil {
				return fmt.Errorf("migration %s: %w\nSQL:\n%s", f, err, stmt)
			}
		}
		base := path.Base(f)
		if len(base) < 4 {
			return fmt.Errorf("unexpected migration filename %s", base)
		}
		version, err := strconv.Atoi(base[:4])
		if err != nil {
			return fmt.Errorf("parse migration version %s: %w", base, err)
		}
		if _, err := conn.Exec(ctx,
			`INSERT INTO goose_db_version (version_id, is_applied) VALUES ($1, true)`, version); err != nil {
			return err
		}
	}
	return nil
}

func TestIntegrationEndToEnd(t *testing.T) {
	dsn := strings.TrimSpace(os.Getenv("TEST_DATABASE_URL"))
	if dsn == "" {
		t.Skip("TEST_DATABASE_URL not set; skipping integration test")
	}
	ctx := context.Background()
	admin, err := pgx.Connect(ctx, dsn)
	if err != nil {
		t.Fatalf("connect TEST_DATABASE_URL: %v", err)
	}
	defer admin.Close(ctx)

	schema := fmt.Sprintf("itest_%d", time.Now().UnixNano())
	if _, err := admin.Exec(ctx, "CREATE SCHEMA "+schema); err != nil {
		t.Fatalf("create schema %s: %v", schema, err)
	}
	defer func() {
		_, _ = admin.Exec(context.Background(), "DROP SCHEMA IF EXISTS "+schema+" CASCADE")
	}()

	cfg, err := pgx.ParseConfig(dsn)
	if err != nil {
		t.Fatal(err)
	}
	cfg.RuntimeParams["search_path"] = schema
	migConn, err := pgx.ConnectConfig(ctx, cfg)
	if err != nil {
		t.Fatal(err)
	}
	if err := applyMigrationsToSchema(ctx, migConn); err != nil {
		migConn.Close(ctx)
		t.Fatalf("apply migrations: %v", err)
	}
	assertConn, err := pgx.ConnectConfig(ctx, cfg)
	if err != nil {
		migConn.Close(ctx)
		t.Fatal(err)
	}
	defer assertConn.Close(ctx)
	migConn.Close(ctx)

	st, err := store.OpenWithSchema(ctx, dsn, schema)
	if err != nil {
		t.Fatalf("open store with schema: %v", err)
	}
	defer st.Close()

	appCfg := config.Config{Version: "itest", APIToken: "secret", Calendar: calendar.Builtin()}
	router := NewRouter(appCfg, st)

	post := func(pathname, body string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, pathname, bytes.NewBufferString(body))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Authorization", "Bearer secret")
		w := httptest.NewRecorder()
		router.ServeHTTP(w, req)
		return w
	}
	get := func(pathname string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodGet, pathname, nil)
		req.Header.Set("Authorization", "Bearer secret")
		w := httptest.NewRecorder()
		router.ServeHTTP(w, req)
		return w
	}
	count := func(query string, args ...any) int64 {
		t.Helper()
		var n int64
		if err := assertConn.QueryRow(ctx, query, args...).Scan(&n); err != nil {
			t.Fatalf("count query %s: %v", query, err)
		}
		return n
	}

	// ① candidate batch write, replay no duplicates, conflict 409.
	batchBody := `{"source":"uzi","idempotency_key":"batch-it-1","candidates":[{"date":"2026-12-25","code":"600000","name":"浦发银行","score":"1.25","coverage":"0.82","band":"A","buy_price":"18.10","stop":"16.00","target":"22.00"}]}`
	if w := post("/api/v1/candidates/batch", batchBody); w.Code != 201 {
		t.Fatalf("candidate batch first want 201 got %d body=%s", w.Code, w.Body)
	}
	if w := post("/api/v1/candidates/batch", batchBody); w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte("replayed")) {
		t.Fatalf("candidate batch replay want 200 replayed got %d body=%s", w.Code, w.Body)
	}
	diffBatch := `{"source":"uzi","idempotency_key":"batch-it-1","candidates":[{"date":"2026-12-25","code":"000001"}]}`
	if w := post("/api/v1/candidates/batch", diffBatch); w.Code != 409 {
		t.Fatalf("candidate batch conflict want 409 got %d body=%s", w.Code, w.Body)
	}
	if n := count(`SELECT count(*) FROM daily_candidates`); n != 1 {
		t.Fatalf("daily_candidates count=%d want 1", n)
	}
	if n := count(`SELECT count(*) FROM ingest_receipts WHERE source='uzi' AND idempotency_key='batch-it-1'`); n != 1 {
		t.Fatalf("batch receipt count=%d want 1", n)
	}

	// ② entries/confirm unconfirmed not stored, accepted, replay, conflict.
	unconfirmed := `{"source":"uzi","idempotency_key":"entry-it-0","code":"600000","entry_date":"2026-12-25","quantity":300,"price":"18.10","confirmed":false}`
	if w := post("/api/v1/entries/confirm", unconfirmed); w.Code != 422 {
		t.Fatalf("unconfirmed entry want 422 got %d body=%s", w.Code, w.Body)
	}
	if n := count(`SELECT count(*) FROM trade_entries`); n != 0 {
		t.Fatalf("unconfirmed wrote trade_entries=%d", n)
	}
	if n := count(`SELECT count(*) FROM positions`); n != 0 {
		t.Fatalf("unconfirmed wrote positions=%d", n)
	}
	entryBody := `{"source":"uzi","idempotency_key":"entry-it-1","code":"600000","name":"浦发银行","entry_date":"2026-12-25","quantity":300,"price":"18.10","confirmed":true}`
	w := post("/api/v1/entries/confirm", entryBody)
	if w.Code != 201 {
		t.Fatalf("entry confirm want 201 got %d body=%s", w.Code, w.Body)
	}
	var entryResp struct {
		Status string `json:"status"`
		Entry  struct {
			ID               int64  `json:"id"`
			Code             string `json:"code"`
			EntryDate        string `json:"entry_date"`
			ExpectedExitDate string `json:"expected_exit_date"`
			CalendarID       string `json:"calendar_id"`
			Quantity         int64  `json:"quantity"`
			Price            string `json:"price"`
			Amount           string `json:"amount"`
			Status           string `json:"status"`
		} `json:"entry"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &entryResp); err != nil {
		t.Fatalf("decode entry response: %v body=%s", err, w.Body)
	}
	if entryResp.Status != "accepted" || entryResp.Entry.ExpectedExitDate != "2026-12-28" ||
		entryResp.Entry.CalendarID != "builtin-1990-2027" || entryResp.Entry.Price != "18.10" ||
		entryResp.Entry.Amount != "5430.00" || entryResp.Entry.Status != "CONFIRMED" {
		t.Fatalf("unexpected entry response: %+v", entryResp)
	}
	w = post("/api/v1/entries/confirm", entryBody)
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte("replayed")) {
		t.Fatalf("entry replay want 200 replayed got %d body=%s", w.Code, w.Body)
	}
	var replayResp struct {
		Entry struct {
			ID int64 `json:"id"`
		} `json:"entry"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &replayResp)
	if replayResp.Entry.ID != entryResp.Entry.ID {
		t.Fatalf("replay entry id=%d want %d", replayResp.Entry.ID, entryResp.Entry.ID)
	}
	diffEntry := `{"source":"uzi","idempotency_key":"entry-it-1","code":"600000","name":"浦发银行","entry_date":"2026-12-25","quantity":300,"price":"18.20","confirmed":true}`
	if w := post("/api/v1/entries/confirm", diffEntry); w.Code != 409 {
		t.Fatalf("entry conflict want 409 got %d body=%s", w.Code, w.Body)
	}
	if n := count(`SELECT count(*) FROM trade_entries`); n != 1 {
		t.Fatalf("trade_entries count=%d want 1", n)
	}
	if n := count(`SELECT count(*) FROM positions WHERE status='CONFIRMED' AND entry_id IS NOT NULL`); n != 1 {
		t.Fatalf("positions projection count=%d want 1", n)
	}
	if n := count(`SELECT count(*) FROM ledger_events WHERE event_type='ENTRY_CONFIRMED'`); n != 1 {
		t.Fatalf("ENTRY_CONFIRMED event count=%d want 1", n)
	}

	// ③ settlement mismatch 422 and exactly one gap even on repeated submit.
	mismatch1 := `{"source":"uzi","idempotency_key":"settle-it-1","code":"600000","entry_date":"2026-12-25","price_date":"2026-12-29","exit_price":"11.20","trade_status":"CONFIRMED"}`
	mismatch2 := `{"source":"uzi","idempotency_key":"settle-it-2","code":"600000","entry_date":"2026-12-25","price_date":"2026-12-29","exit_price":"11.20","trade_status":"CONFIRMED"}`
	if w := post("/api/v1/settlements/submit", mismatch1); w.Code != 422 {
		t.Fatalf("mismatch 1 want 422 got %d body=%s", w.Code, w.Body)
	}
	if w := post("/api/v1/settlements/submit", mismatch2); w.Code != 422 {
		t.Fatalf("mismatch 2 want 422 got %d body=%s", w.Code, w.Body)
	}
	if n := count(`SELECT count(*) FROM settlement_gaps`); n != 1 {
		t.Fatalf("settlement_gaps count=%d want 1", n)
	}
	if n := count(`SELECT count(*) FROM settlement_gaps WHERE status='OPEN' AND code='600000' AND entry_date='2026-12-25' AND expected_exit_date='2026-12-28' AND received_price_date='2026-12-29'`); n != 1 {
		t.Fatalf("open gap matching row count=%d want 1", n)
	}

	// ④ ledger_events UPDATE/DELETE rejected by trigger.
	if _, err := assertConn.Exec(ctx, `UPDATE ledger_events SET payload='{}'::jsonb`); err == nil {
		t.Fatal("UPDATE ledger_events must be rejected by append-only trigger")
	}
	if _, err := assertConn.Exec(ctx, `DELETE FROM ledger_events`); err == nil {
		t.Fatal("DELETE ledger_events must be rejected by append-only trigger")
	}
	if n := count(`SELECT count(*) FROM ledger_events`); n < 1 {
		t.Fatalf("ledger_events unexpectedly empty: %d", n)
	}

	// ⑤ query endpoints return data with decimal-string money.
	w = get("/api/v1/dashboard")
	if w.Code != 200 {
		t.Fatalf("dashboard want 200 got %d body=%s", w.Code, w.Body)
	}
	var dash map[string]any
	if err := json.Unmarshal(w.Body.Bytes(), &dash); err != nil {
		t.Fatalf("dashboard json: %v", err)
	}
	if dash["candidates_total"].(float64) != 1 || dash["positions_total"].(float64) != 1 ||
		dash["gaps_open"].(float64) != 1 || dash["gaps_total"].(float64) != 1 {
		t.Fatalf("unexpected dashboard counts: %s", w.Body)
	}
	cal := dash["calendar"].(map[string]any)
	if cal["id"] != "builtin-1990-2027" || cal["count"].(float64) != 9040 {
		t.Fatalf("unexpected dashboard calendar: %+v", cal)
	}
	recent := dash["recent_events"].([]any)
	if len(recent) == 0 || len(recent) > 10 {
		t.Fatalf("unexpected recent_events len=%d", len(recent))
	}

	w = get("/api/v1/candidates?date=2026-12-25&band=A&limit=10")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"buy_price":"18.10"`)) ||
		!bytes.Contains(w.Body.Bytes(), []byte(`"score":"1.25"`)) ||
		!bytes.Contains(w.Body.Bytes(), []byte(`"coverage":"0.82"`)) {
		t.Fatalf("candidates query=%d body=%s", w.Code, w.Body)
	}
	w = get("/api/v1/positions?status=CONFIRMED")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"avg_cost":"18.10"`)) ||
		!bytes.Contains(w.Body.Bytes(), []byte(`"expected_exit_date":"2026-12-28"`)) {
		t.Fatalf("positions query=%d body=%s", w.Code, w.Body)
	}
	w = get("/api/v1/gaps?status=OPEN")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"received_price_date":"2026-12-29"`)) ||
		!bytes.Contains(w.Body.Bytes(), []byte(`"status":"OPEN"`)) {
		t.Fatalf("gaps query=%d body=%s", w.Code, w.Body)
	}
	w = get("/api/v1/audits")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"items":[]`)) {
		t.Fatalf("audits query=%d body=%s", w.Code, w.Body)
	}

	// ⑥ schema version query >= 2 (and readyz reports it).
	v, err := st.SchemaVersion(ctx)
	if err != nil {
		t.Fatalf("SchemaVersion: %v", err)
	}
	if v < 2 {
		t.Fatalf("schema version=%d want >= 2", v)
	}
	w = get("/readyz")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"schema_version":2`)) {
		t.Fatalf("readyz want 200 schema_version 2 got %d body=%s", w.Code, w.Body)
	}
}
