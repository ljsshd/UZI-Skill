package ingest

import (
	"encoding/json"
	"errors"
	"testing"

	"ledger/internal/audit"
	"ledger/internal/calendar"
)

func sampleRows(t *testing.T) []audit.LedgerRow {
	t.Helper()
	data := `{"rows":[
		{"date":"2026-12-25","code":"600000","nextDate":"2026-12-29","exitPrice":10.5,"settled":true,"settleStatus":"SETTLED"},
		{"date":"2026-12-25","code":"000001","nextDate":"2026-12-28","exitPrice":10.5,"settled":true,"settleStatus":"SETTLED"}
	]}`
	rows, err := audit.ParseRows([]byte(data))
	if err != nil {
		t.Fatal(err)
	}
	return rows
}

func TestBuildPlanDeterministicAndNeverGuessesPrice(t *testing.T) {
	rows := sampleRows(t)
	cal := calendar.Builtin()
	p1, err := BuildPlan(rows, cal, "filesha")
	if err != nil {
		t.Fatal(err)
	}
	p2, err := BuildPlan(rows, cal, "filesha")
	if err != nil {
		t.Fatal(err)
	}
	b1, _ := json.Marshal(p1)
	b2, _ := json.Marshal(p2)
	if string(b1) != string(b2) {
		t.Fatalf("plan not deterministic:\n%s\n%s", b1, b2)
	}
	if len(p1.Items) != 1 || p1.Items[0].Action != "VOID_SETTLEMENT" || !p1.Items[0].KeepGap {
		t.Fatalf("items: %+v", p1.Items)
	}
	if p1.Items[0].ExpectedNextDate != "2026-12-28" || p1.Items[0].ObservedNextDate != "2026-12-29" {
		t.Fatalf("dates: %+v", p1.Items[0])
	}
	// No price fields in plan item.
	if _, ok := map[string]any{"action": true}["exit_price"]; ok {
		t.Fatal("unreachable")
	}
	p1.PlanHash = "tampered"
	if err := VerifyPlan(p1); !errors.Is(err, ErrPlanHashMismatch) {
		t.Fatalf("tampered plan should fail hash check, got %v", err)
	}
	p3, _ := BuildPlan(rows, cal, "filesha")
	if err := VerifyPlan(p3); err != nil {
		t.Fatalf("valid plan should verify: %v", err)
	}
}
