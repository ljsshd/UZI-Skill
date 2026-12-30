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
	"ledger/internal/settlement"
)

type fakeBackend struct {
	receipts map[string]string
	cands    []ledger.Candidate
	settles  []settlement.Request
	gaps     []settlement.Gap
	failPing bool
}

func newFake() *fakeBackend { return &fakeBackend{receipts: map[string]string{}} }

func (f *fakeBackend) Ping(ctx context.Context) error {
	if f.failPing {
		return errors.New("down")
	}
	return nil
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
	f.gaps = append(f.gaps, gap)
	return nil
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
	}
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
	// No DB: valid request must 503.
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
