package audit

import (
	"encoding/json"
	"errors"
	"reflect"
	"testing"

	"ledger/internal/calendar"
)

const sampleJSON = `{
  "rows": [
    {"date":"2026-12-25","code":"600000","name":"A","score":1.2,"coverage":0.8,"band":"A","nextDate":"2026-12-29","nextOpen":10,"nextHigh":11,"nextLow":9.5,"nextClose":10.5,"exitPrice":10.5,"settled":true,"settleStatus":"SETTLED"},
    {"date":"2026-12-25","code":"600000","name":"A","score":1.1,"coverage":0.7,"band":"A","nextDate":"2026-12-28","nextOpen":10,"nextHigh":11,"nextLow":9.5,"nextClose":10.5,"exitPrice":10.5,"settled":true,"settleStatus":"SETTLED"},
    {"date":"2026-12-28","code":"000001","name":"B","band":"B","nextDate":"2026-12-29","exitPrice":11.0,"settled":false,"settleStatus":"GAP","failureReason":"sample gap"},
    {"date":"2026-12-28","code":"000002","name":"C","band":"B","nextDate":"2026-12-29","settled":true}
  ]
}`

func TestAnalyzeReportDeterministic(t *testing.T) {
	rows, err := ParseRows([]byte(sampleJSON))
	if err != nil {
		t.Fatal(err)
	}
	cal := calendar.Builtin()
	sha := "abc123"
	r1, err := Analyze(rows, cal, sha)
	if err != nil {
		t.Fatal(err)
	}
	r2, err := Analyze(rows, cal, sha)
	if err != nil {
		t.Fatal(err)
	}
	b1, _ := json.Marshal(r1)
	b2, _ := json.Marshal(r2)
	if string(b1) != string(b2) {
		t.Fatalf("repeat runs differ:\n%s\n%s", b1, b2)
	}
	if r1.TotalRows != 4 || r1.SettledCount != 3 {
		t.Fatalf("counts: total=%d settled=%d", r1.TotalRows, r1.SettledCount)
	}
	if r1.BandCounts["A"] != 2 || r1.BandCounts["B"] != 2 {
		t.Fatalf("bands: %+v", r1.BandCounts)
	}
	if r1.PollutionCount != 1 || r1.PollutionRows[0].RowIndex != 0 {
		t.Fatalf("pollution: %+v", r1.PollutionRows)
	}
	if r1.PollutionRows[0].ExpectedNextDate != "2026-12-28" || r1.PollutionRows[0].NextDate != "2026-12-29" {
		t.Fatalf("pollution dates: %+v", r1.PollutionRows[0])
	}
	if r1.DuplicateGroupCount != 1 || len(r1.Duplicates[0].RowIndices) != 2 {
		t.Fatalf("duplicates: %+v", r1.Duplicates)
	}
	// row 2 has settleStatus GAP, row 3 settled but exitPrice missing.
	if r1.GapCount != 2 {
		t.Fatalf("gaps: %+v", r1.Gaps)
	}
	if r1.FileSHA256 != sha {
		t.Fatalf("sha mismatch")
	}
}

func TestAnalyzeMissingCalendarCoverageErrors(t *testing.T) {
	rows := []LedgerRow{{RowIndex: 0, Date: "2028-01-03", Code: "600000"}}
	_, err := Analyze(rows, calendar.Builtin(), "x")
	if !errors.Is(err, calendar.ErrCalendarMissing) {
		t.Fatalf("want ErrCalendarMissing, got %v", err)
	}
}

func TestParseRowsArrayForm(t *testing.T) {
	rows, err := ParseRows([]byte(`[{"date":"2026-12-25","code":"1"}]`))
	if err != nil || len(rows) != 1 || rows[0].RowIndex != 0 {
		t.Fatalf("rows=%+v err=%v", rows, err)
	}
	var noRows map[string]any
	_, _ = ParseRows([]byte(`{"x":1}`))
	_ = noRows
	if _, err := ParseRows([]byte(`{"x":1}`)); err == nil {
		t.Fatal("expected missing rows error")
	}
}

func TestFindPollutionOnlyKnownRows(t *testing.T) {
	rows := []LedgerRow{{RowIndex: 0, Date: "2026-12-25", Code: "x", NextDate: "2026-12-28"}}
	p, err := FindPollution(rows, calendar.Builtin())
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(p, []PollutionRow{}) {
		t.Fatalf("expected empty non-nil slice, got %#v", p)
	}
}
