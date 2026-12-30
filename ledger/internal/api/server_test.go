package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"ledger/internal/calendar"
	"ledger/internal/config"
	"ledger/internal/ledger"
	"ledger/internal/query"
	"ledger/internal/settlement"
)

type fakeBackend struct {
	receipts      map[string]string
	cands         []ledger.Candidate
	settles       []settlement.Request
	gaps          []settlement.Gap
	failPing      bool
	failSaveGap   bool
	schemaVersion int
	schemaErr     error

	confirmCalls int
	entryInputs  []query.EntryInput
	entries      map[string]query.EntryRecord

	dashboard     query.Dashboard
	dashboardErr  error
	candidateRows []query.CandidateRow
	candidatesErr error
	positionRows  []query.PositionRow
	positionsErr  error
	gapRows       []query.GapRow
	gapsErr       error
	auditRows     []query.AuditRow
	auditsErr     error
}

func newFake() *fakeBackend {
	return &fakeBackend{
		receipts:      map[string]string{},
		entries:       map[string]query.EntryRecord{},
		schemaVersion: config.ExpectedSchemaVersion,
	}
}

func (f *fakeBackend) Ping(ctx context.Context) error {
	if f.failPing {
		return errors.New("down")
	}
	return nil
}
func (f *fakeBackend) SchemaVersion(ctx context.Context) (int, error) {
	if f.schemaErr != nil {
		return 0, f.schemaErr
	}
	return f.schemaVersion, nil
}
func (f *fakeBackend) FindReceipt(ctx context.Context, source, key string) (string, bool, error) {
	h, ok := f.receipts[source+"|"+key]
	return h, ok, nil
}
func (f *fakeBackend) SaveCandidates(ctx context.Context, source, key, contentHash string, cands []ledger.Candidate) error {
	if existing, ok := f.receipts[source+"|"+key]; ok && existing != contentHash {
		return ledger.ErrIdempotencyConflict
	}
	f.receipts[source+"|"+key] = contentHash
	f.cands = append(f.cands, cands...)
	return nil
}
func (f *fakeBackend) SaveSettlement(ctx context.Context, source, key, contentHash string, req settlement.Request) error {
	if existing, ok := f.receipts[source+"|"+key]; ok && existing != contentHash {
		return ledger.ErrIdempotencyConflict
	}
	f.receipts[source+"|"+key] = contentHash
	f.settles = append(f.settles, req)
	return nil
}
func (f *fakeBackend) SaveGap(ctx context.Context, gap settlement.Gap) error {
	if f.failSaveGap {
		return errors.New("gap write failed")
	}
	f.gaps = append(f.gaps, gap)
	return nil
}
func (f *fakeBackend) ConfirmEntry(ctx context.Context, in query.EntryInput) (query.EntryRecord, bool, error) {
	f.confirmCalls++
	f.entryInputs = append(f.entryInputs, in)
	id := in.Source + "|" + in.IdempotencyKey
	if existing, ok := f.receipts[id]; ok {
		if existing != in.ContentHash {
			return query.EntryRecord{}, false, ledger.ErrIdempotencyConflict
		}
		return f.entries[id], true, nil
	}
	f.receipts[id] = in.ContentHash
	rec := query.EntryRecord{
		ID:               int64(len(f.entries) + 1),
		Code:             in.Code,
		Name:             in.Name,
		EntryDate:        in.EntryDate,
		ExpectedExitDate: in.ExpectedExitDate,
		CalendarID:       in.CalendarID,
		Quantity:         in.Quantity,
		Price:            in.Price.String(),
		Amount:           in.Amount.String(),
		Status:           "CONFIRMED",
	}
	f.entries[id] = rec
	return rec, false, nil
}
func (f *fakeBackend) Dashboard(ctx context.Context) (query.Dashboard, error) {
	if f.dashboardErr != nil {
		return query.Dashboard{}, f.dashboardErr
	}
	return f.dashboard, nil
}
func (f *fakeBackend) ListCandidates(ctx context.Context, date, band string, limit int) ([]query.CandidateRow, error) {
	return f.candidateRows, f.candidatesErr
}
func (f *fakeBackend) ListPositions(ctx context.Context, status string, limit int) ([]query.PositionRow, error) {
	return f.positionRows, f.positionsErr
}
func (f *fakeBackend) ListGaps(ctx context.Context, status string, limit int) ([]query.GapRow, error) {
	return f.gapRows, f.gapsErr
}
func (f *fakeBackend) ListAudits(ctx context.Context, limit int) ([]query.AuditRow, error) {
	return f.auditRows, f.auditsErr
}

func cfg() config.Config {
	return config.Config{Version: "test-1", APIToken: "secret", Calendar: calendar.Builtin()}
}

func doReq(t *testing.T, r http.Handler, method, path, token, body string) *httptest.ResponseRecorder {
	t.Helper()
	req := httptest.NewRequest(method, path, bytes.NewBufferString(body))
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	w := httptest.NewRecorder()
	r.ServeHTTP(w, req)
	return w
}

func TestHealthVersionReadyNoDB(t *testing.T) {
	r := NewRouter(cfg(), nil)
	if w := doReq(t, r, "GET", "/healthz", "", ""); w.Code != 200 {
		t.Fatalf("healthz=%d", w.Code)
	}
	w := doReq(t, r, "GET", "/version", "", "")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte("test-1")) {
		t.Fatalf("version=%d body=%s", w.Code, w.Body)
	}
	w = doReq(t, r, "GET", "/readyz", "", "")
	if w.Code != 503 {
		t.Fatalf("readyz no db want 503 got %d", w.Code)
	}
}

func TestReadyzWithBackend(t *testing.T) {
	f := newFake()
	r := NewRouter(cfg(), f)
	if w := doReq(t, r, "GET", "/readyz", "", ""); w.Code != 200 {
		t.Fatalf("readyz want 200 got %d", w.Code)
	} else if !bytes.Contains(w.Body.Bytes(), []byte(`"schema_version":2`)) {
		t.Fatalf("readyz body missing schema_version: %s", w.Body)
	}
	f.schemaVersion = 1
	w := doReq(t, r, "GET", "/readyz", "", "")
	if w.Code != 503 || !bytes.Contains(w.Body.Bytes(), []byte("schema_mismatch")) ||
		!bytes.Contains(w.Body.Bytes(), []byte(`"schema_version":1`)) ||
		!bytes.Contains(w.Body.Bytes(), []byte(`"expected_schema_version":2`)) {
		t.Fatalf("schema mismatch readyz=%d body=%s", w.Code, w.Body)
	}
	f.schemaVersion = config.ExpectedSchemaVersion
	f.schemaErr = errors.New("query failed")
	if w := doReq(t, r, "GET", "/readyz", "", ""); w.Code != 503 {
		t.Fatalf("schema query error want 503 got %d", w.Code)
	}
	f.schemaErr = nil
	f.failPing = true
	if w := doReq(t, r, "GET", "/readyz", "", ""); w.Code != 503 {
		t.Fatalf("readyz failing ping want 503 got %d", w.Code)
	}
}

func TestBearerAuth(t *testing.T) {
	r := NewRouter(cfg(), nil)
	body := `{"source":"uzi","idempotency_key":"k","candidates":[{"date":"2026-12-25","code":"600000"}]}`
	if w := doReq(t, r, "POST", "/api/v1/candidates/batch", "", body); w.Code != 401 {
		t.Fatalf("missing token want 401 got %d", w.Code)
	}
	if w := doReq(t, r, "POST", "/api/v1/candidates/batch", "wrong", body); w.Code != 401 {
		t.Fatalf("wrong token want 401 got %d", w.Code)
	}
	// Valid token but no DB -> 503, not fake success.
	if w := doReq(t, r, "POST", "/api/v1/candidates/batch", "secret", body); w.Code != 503 {
		t.Fatalf("valid no-db want 503 got %d body=%s", w.Code, w.Body)
	}
}

func TestCandidateBatchRejectsOverTenPerDay(t *testing.T) {
	r := NewRouter(cfg(), newFake())
	var cands []map[string]string
	for i := 0; i < 11; i++ {
		cands = append(cands, map[string]string{"date": "2026-12-25", "code": fmt.Sprintf("%06d", i)})
	}
	b, _ := json.Marshal(map[string]any{"source": "uzi", "idempotency_key": "k1", "candidates": cands})
	w := doReq(t, r, "POST", "/api/v1/candidates/batch", "secret", string(b))
	if w.Code != 400 || !bytes.Contains(w.Body.Bytes(), []byte("too_many_daily_candidates")) {
		t.Fatalf("want 400 too_many, got %d body=%s", w.Code, w.Body)
	}
}

func TestCandidateBatchIdempotencyAndNoDB(t *testing.T) {
	body := `{"source":"uzi","idempotency_key":"batch-1","candidates":[{"date":"2026-12-25","code":"600000"}]}`
	rNo := NewRouter(cfg(), nil)
	if w := doReq(t, rNo, "POST", "/api/v1/candidates/batch", "secret", body); w.Code != 503 {
		t.Fatalf("no db want 503 got %d", w.Code)
	}
	f := newFake()
	r := NewRouter(cfg(), f)
	if w := doReq(t, r, "POST", "/api/v1/candidates/batch", "secret", body); w.Code != 201 {
		t.Fatalf("first accept want 201 got %d body=%s", w.Code, w.Body)
	}
	w := doReq(t, r, "POST", "/api/v1/candidates/batch", "secret", body)
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"replayed"`)) {
		t.Fatalf("replay want 200 replayed got %d body=%s", w.Code, w.Body)
	}
	diff := `{"source":"uzi","idempotency_key":"batch-1","candidates":[{"date":"2026-12-25","code":"000001"}]}`
	if w := doReq(t, r, "POST", "/api/v1/candidates/batch", "secret", diff); w.Code != 409 {
		t.Fatalf("different content want 409 got %d body=%s", w.Code, w.Body)
	}
}

func TestSettlementDateMismatchRejectedAndGapRecorded(t *testing.T) {
	f := newFake()
	r := NewRouter(cfg(), f)
	body := `{"source":"uzi","idempotency_key":"s1","code":"600000","entry_date":"2026-12-25","expected_exit_date":"2026-12-28","price_date":"2026-12-29","exit_price":"11.20","trade_status":"CONFIRMED"}`
	w := doReq(t, r, "POST", "/api/v1/settlements/submit", "secret", body)
	if w.Code != 422 {
		t.Fatalf("mismatch want 422 got %d body=%s", w.Code, w.Body)
	}
	if len(f.gaps) != 1 || f.gaps[0].ExpectedExitDate != "2026-12-28" || f.gaps[0].ReceivedPriceDate != "2026-12-29" {
		t.Fatalf("gap not recorded correctly: %+v", f.gaps)
	}
	if len(f.settles) != 0 {
		t.Fatalf("rejected settlement must not be booked")
	}
}

func TestSettlementMismatchGapSaveFailureReturns503(t *testing.T) {
	f := newFake()
	f.failSaveGap = true
	r := NewRouter(cfg(), f)
	body := `{"source":"uzi","idempotency_key":"s1b","code":"600000","entry_date":"2026-12-25","price_date":"2026-12-29","exit_price":"11.20","trade_status":"CONFIRMED"}`
	w := doReq(t, r, "POST", "/api/v1/settlements/submit", "secret", body)
	if w.Code != 503 || !bytes.Contains(w.Body.Bytes(), []byte("database_unavailable")) {
		t.Fatalf("gap save failure want 503 database_unavailable, got %d body=%s", w.Code, w.Body)
	}
	// No DB on mismatch: must not pretend gap was left.
	rNo := NewRouter(cfg(), nil)
	w = doReq(t, rNo, "POST", "/api/v1/settlements/submit", "secret", body)
	if w.Code != 503 || !bytes.Contains(w.Body.Bytes(), []byte("database_unavailable")) {
		t.Fatalf("mismatch no-db want 503 database_unavailable, got %d body=%s", w.Code, w.Body)
	}
}

func TestSettlementAcceptedNoDB503AndWithDBReplay(t *testing.T) {
	body := `{"source":"uzi","idempotency_key":"s2","code":"600000","entry_date":"2026-12-25","price_date":"2026-12-28","exit_price":"11.20","trade_status":"CONFIRMED"}`
	rNo := NewRouter(cfg(), nil)
	if w := doReq(t, rNo, "POST", "/api/v1/settlements/submit", "secret", body); w.Code != 503 {
		t.Fatalf("valid no-db want 503 got %d body=%s", w.Code, w.Body)
	}
	f := newFake()
	r := NewRouter(cfg(), f)
	if w := doReq(t, r, "POST", "/api/v1/settlements/submit", "secret", body); w.Code != 201 {
		t.Fatalf("accepted want 201 got %d body=%s", w.Code, w.Body)
	}
	if w := doReq(t, r, "POST", "/api/v1/settlements/submit", "secret", body); w.Code != 200 {
		t.Fatalf("replay want 200 got %d body=%s", w.Code, w.Body)
	}
	diff := `{"source":"uzi","idempotency_key":"s2","code":"600000","entry_date":"2026-12-25","price_date":"2026-12-28","exit_price":"99.00","trade_status":"CONFIRMED"}`
	if w := doReq(t, r, "POST", "/api/v1/settlements/submit", "secret", diff); w.Code != 409 {
		t.Fatalf("diff content want 409 got %d", w.Code)
	}
}

func TestQueryEndpointsDataAndNoDB(t *testing.T) {
	f := newFake()
	score := "1.25"
	buy := "18.10"
	avg := "18.10"
	f.dashboard = query.Dashboard{
		CandidatesTotal:  2,
		CandidatesByBand: map[string]int64{"A": 1, "unknown": 1},
		GapsOpen:         1,
		GapsTotal:        1,
		PositionsTotal:   1,
		RecentEvents: []query.RecentEvent{{
			ID: 1, EventID: "evt-1", EventType: "ENTRY_CONFIRMED", Source: "uzi",
			AggregateType: "position", AggregateID: "600000", CreatedAt: "2026-12-25T00:00:00Z",
		}},
	}
	f.candidateRows = []query.CandidateRow{{
		Date: "2026-12-25", Code: "600000", Name: strPtr("浦发银行"), Score: &score,
		Band: strPtr("A"), BuyPrice: &buy, Source: "uzi", CreatedAt: "2026-12-25T00:00:00Z",
	}}
	f.positionRows = []query.PositionRow{{
		Code: "600000", Name: strPtr("浦发银行"), Quantity: 300, AvgCost: avg,
		Status: "CONFIRMED", UpdatedAt: "2026-12-25T00:00:00Z",
	}}
	f.gapRows = []query.GapRow{{
		ID: 1, Code: "600000", EntryDate: "2026-12-25", ExpectedExitDate: "2026-12-28",
		ReceivedPriceDate: "2026-12-29", Reason: "mismatch", Status: "OPEN", CreatedAt: "2026-12-25T00:00:00Z",
	}}
	f.auditRows = []query.AuditRow{{
		ID: 1, FileSHA256: "abc", CalendarID: "builtin-1990-2027",
		Report: json.RawMessage(`{"total_rows":3}`), CreatedAt: "2026-12-25T00:00:00Z",
	}}
	r := NewRouter(cfg(), f)

	w := doReq(t, r, "GET", "/api/v1/dashboard", "secret", "")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"trading_day_count"`)) {
		// Dashboard calendar uses count field (not trading_day_count); check expected keys.
		if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"count":9040`)) {
			t.Fatalf("dashboard=%d body=%s", w.Code, w.Body)
		}
	}
	var dash map[string]any
	_ = json.Unmarshal(w.Body.Bytes(), &dash)
	cal := dash["calendar"].(map[string]any)
	if cal["id"] != "builtin-1990-2027" || cal["count"].(float64) != 9040 {
		t.Fatalf("dashboard calendar=%+v", cal)
	}
	bands := dash["candidates_by_band"].(map[string]any)
	if bands["unknown"].(float64) != 1 {
		t.Fatalf("bands=%+v", bands)
	}

	for path, wantMoney := range map[string]string{
		"/api/v1/candidates?date=2026-12-25&band=A&limit=10": `"buy_price":"18.10"`,
		"/api/v1/positions?status=CONFIRMED":                 `"avg_cost":"18.10"`,
	} {
		w := doReq(t, r, "GET", path, "secret", "")
		if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"count":1`)) || !bytes.Contains(w.Body.Bytes(), []byte(wantMoney)) {
			t.Fatalf("%s=%d body=%s", path, w.Code, w.Body)
		}
	}
	w = doReq(t, r, "GET", "/api/v1/gaps?status=OPEN", "secret", "")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"received_price_date":"2026-12-29"`)) {
		t.Fatalf("gaps=%d body=%s", w.Code, w.Body)
	}
	w = doReq(t, r, "GET", "/api/v1/audits", "secret", "")
	if w.Code != 200 || !bytes.Contains(w.Body.Bytes(), []byte(`"file_sha256":"abc"`)) {
		t.Fatalf("audits=%d body=%s", w.Code, w.Body)
	}
}

func TestQueryEndpointsValidationAndNoDB(t *testing.T) {
	r := NewRouter(cfg(), newFake())
	if w := doReq(t, r, "GET", "/api/v1/candidates?date=2026-13-99", "secret", ""); w.Code != 400 {
		t.Fatalf("bad date want 400 got %d body=%s", w.Code, w.Body)
	}
	if w := doReq(t, r, "GET", "/api/v1/candidates?limit=abc", "secret", ""); w.Code != 400 {
		t.Fatalf("bad limit want 400 got %d body=%s", w.Code, w.Body)
	}
	if w := doReq(t, r, "GET", "/api/v1/candidates?limit=501", "secret", ""); w.Code != 400 {
		t.Fatalf("limit over max want 400 got %d body=%s", w.Code, w.Body)
	}
	rNo := NewRouter(cfg(), nil)
	for _, path := range []string{
		"/api/v1/dashboard", "/api/v1/candidates", "/api/v1/positions",
		"/api/v1/gaps", "/api/v1/audits",
	} {
		w := doReq(t, rNo, "GET", path, "secret", "")
		if w.Code != 503 || !bytes.Contains(w.Body.Bytes(), []byte("database_unavailable")) {
			t.Fatalf("%s no-db want 503 database_unavailable got %d body=%s", path, w.Code, w.Body)
		}
	}
	// DB error also maps to 503.
	f := newFake()
	f.dashboardErr = errors.New("boom")
	rErr := NewRouter(cfg(), f)
	if w := doReq(t, rErr, "GET", "/api/v1/dashboard", "secret", ""); w.Code != 503 {
		t.Fatalf("db error dashboard want 503 got %d", w.Code)
	}
}

func strPtr(s string) *string { return &s }

func TestEntryConfirmValidationAndNormalFlow(t *testing.T) {
	f := newFake()
	r := NewRouter(cfg(), f)

	// Unconfirmed: 422 and no write calls.
	unconfirmed := `{"source":"uzi","idempotency_key":"e0","code":"600000","entry_date":"2026-12-25","quantity":100,"price":"10.00","confirmed":false}`
	w := doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", unconfirmed)
	if w.Code != 422 || !bytes.Contains(w.Body.Bytes(), []byte("unconfirmed_entry_not_recorded")) {
		t.Fatalf("unconfirmed want 422, got %d body=%s", w.Code, w.Body)
	}
	if f.confirmCalls != 0 || len(f.receipts) != 0 || len(f.entries) != 0 {
		t.Fatalf("unconfirmed must not write anything: calls=%d receipts=%v entries=%v", f.confirmCalls, f.receipts, f.entries)
	}

	// Non-trading day 2026-12-26 (Saturday).
	nonTrading := `{"source":"uzi","idempotency_key":"e1","code":"600000","entry_date":"2026-12-26","quantity":100,"price":"10.00","confirmed":true}`
	w = doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", nonTrading)
	if w.Code != 422 || !bytes.Contains(w.Body.Bytes(), []byte("invalid_entry_date")) {
		t.Fatalf("non-trading want 422 invalid_entry_date got %d body=%s", w.Code, w.Body)
	}
	// Holiday 2026-10-01.
	holiday := `{"source":"uzi","idempotency_key":"e2","code":"600000","entry_date":"2026-10-01","quantity":100,"price":"10.00","confirmed":true}`
	w = doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", holiday)
	if w.Code != 422 || !bytes.Contains(w.Body.Bytes(), []byte("invalid_entry_date")) {
		t.Fatalf("holiday want 422 invalid_entry_date got %d body=%s", w.Code, w.Body)
	}
	// Outside coverage -> calendar_missing.
	outside := `{"source":"uzi","idempotency_key":"e3","code":"600000","entry_date":"2028-01-03","quantity":100,"price":"10.00","confirmed":true}`
	w = doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", outside)
	if w.Code != 422 || !bytes.Contains(w.Body.Bytes(), []byte("calendar_missing")) {
		t.Fatalf("outside coverage want 422 calendar_missing got %d body=%s", w.Code, w.Body)
	}
	lastDay := `{"source":"uzi","idempotency_key":"e3b","code":"600000","entry_date":"2027-12-31","quantity":100,"price":"10.00","confirmed":true}`
	w = doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", lastDay)
	if w.Code != 422 || !bytes.Contains(w.Body.Bytes(), []byte("calendar_missing")) {
		t.Fatalf("last day next missing want 422 calendar_missing got %d body=%s", w.Code, w.Body)
	}
	if f.confirmCalls != 0 {
		t.Fatalf("rejected validations must not call ConfirmEntry, calls=%d", f.confirmCalls)
	}

	// Overflow -> 400.
	overflow := `{"source":"uzi","idempotency_key":"e4","code":"600000","entry_date":"2026-12-25","quantity":900000000000000000,"price":"100.00","confirmed":true}`
	w = doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", overflow)
	if w.Code != 400 || !bytes.Contains(w.Body.Bytes(), []byte("amount_overflow")) {
		t.Fatalf("overflow want 400 amount_overflow got %d body=%s", w.Code, w.Body)
	}

	// Normal accepted flow.
	valid := `{"source":"uzi","idempotency_key":"entry-1","code":"600000","name":"浦发银行","entry_date":"2026-12-25","quantity":300,"price":"18.10","confirmed":true}`
	w = doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", valid)
	if w.Code != 201 {
		t.Fatalf("valid want 201 got %d body=%s", w.Code, w.Body)
	}
	var resp struct {
		Status string            `json:"status"`
		Entry  query.EntryRecord `json:"entry"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &resp); err != nil {
		t.Fatal(err)
	}
	if resp.Status != "accepted" || resp.Entry.Code != "600000" || resp.Entry.ExpectedExitDate != "2026-12-28" ||
		resp.Entry.CalendarID != "builtin-1990-2027" || resp.Entry.Quantity != 300 ||
		resp.Entry.Price != "18.10" || resp.Entry.Amount != "5430.00" || resp.Entry.Status != "CONFIRMED" {
		t.Fatalf("unexpected entry response: %+v", resp)
	}
	// Replay same content -> 200 replayed, same id.
	w = doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", valid)
	if w.Code != 200 {
		t.Fatalf("replay want 200 got %d body=%s", w.Code, w.Body)
	}
	var replay struct {
		Status string            `json:"status"`
		Entry  query.EntryRecord `json:"entry"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &replay)
	if replay.Status != "replayed" || replay.Entry.ID != resp.Entry.ID {
		t.Fatalf("unexpected replay: %+v", replay)
	}
	// Same key different content -> 409.
	diff := `{"source":"uzi","idempotency_key":"entry-1","code":"600000","name":"浦发银行","entry_date":"2026-12-25","quantity":300,"price":"18.20","confirmed":true}`
	w = doReq(t, r, "POST", "/api/v1/entries/confirm", "secret", diff)
	if w.Code != 409 || !bytes.Contains(w.Body.Bytes(), []byte("idempotency_conflict")) {
		t.Fatalf("conflict want 409 got %d body=%s", w.Code, w.Body)
	}

	// No DB valid request -> 503.
	rNo := NewRouter(cfg(), nil)
	w = doReq(t, rNo, "POST", "/api/v1/entries/confirm", "secret", valid)
	if w.Code != 503 || !bytes.Contains(w.Body.Bytes(), []byte("database_unavailable")) {
		t.Fatalf("no-db entry want 503 got %d body=%s", w.Code, w.Body)
	}
}
