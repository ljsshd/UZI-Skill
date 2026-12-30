package calendar

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"testing"
)

func TestNextTradingDayHolidayAndWeekend(t *testing.T) {
	c := Builtin()
	cases := []struct {
		date string
		want string
	}{
		{"2026-12-25", "2026-12-28"}, // Friday -> Monday
		{"2026-12-24", "2026-12-25"},
		{"2026-12-28", "2026-12-29"},
		{"2026-12-29", "2026-12-30"},
		{"2026-12-30", "2026-12-31"},
		{"2026-12-31", "2027-01-04"}, // skips 2027-01-01 holiday + weekend
		{"2027-01-04", "2027-01-05"},
		{"2026-09-30", "2026-10-08"}, // National Day holiday 10-01..10-07
		{"2027-02-04", "2027-02-15"}, // Spring Festival 02-05..02-14
		{"2025-12-31", "2026-01-05"}, // cross-year
	}
	for _, tc := range cases {
		got, err := c.NextTradingDay(tc.date)
		if err != nil {
			t.Fatalf("NextTradingDay(%s): %v", tc.date, err)
		}
		if got != tc.want {
			t.Errorf("NextTradingDay(%s)=%s want %s", tc.date, got, tc.want)
		}
	}
}

func TestIsTradingDay(t *testing.T) {
	c := Builtin()
	open, err := c.IsTradingDay("2026-12-25")
	if err != nil || !open {
		t.Fatalf("2026-12-25 should be trading day, got %v err=%v", open, err)
	}
	closed, err := c.IsTradingDay("2027-01-01")
	if err != nil || closed {
		t.Fatalf("2027-01-01 should be closed, got %v err=%v", closed, err)
	}
	weekend, err := c.IsTradingDay("2026-12-26")
	if err != nil || weekend {
		t.Fatalf("2026-12-26 should be closed, got %v err=%v", weekend, err)
	}
	// National Day closed days 2026-10-01..07.
	for day := 1; day <= 7; day++ {
		d := "2026-10-0" + string(rune('0'+day))
		ok, err := c.IsTradingDay(d)
		if err != nil || ok {
			t.Fatalf("%s should be closed, got %v err=%v", d, ok, err)
		}
	}
	// Spring Festival closed days 2027-02-05..14.
	for day := 5; day <= 14; day++ {
		d := "2027-02-"
		if day < 10 {
			d += "0"
		}
		d += string(rune('0'+day/10)) + string(rune('0'+day%10))
		if day < 10 {
			d = "2027-02-0" + string(rune('0'+day))
		}
		ok, err := c.IsTradingDay(d)
		if err != nil || ok {
			t.Fatalf("%s should be closed, got %v err=%v", d, ok, err)
		}
	}
}

func TestCalendarCoverageBoundaries(t *testing.T) {
	c := Builtin()
	ok, err := c.IsTradingDay("1990-12-19")
	if err != nil || !ok {
		t.Fatalf("1990-12-19 should be covered trading day, got %v err=%v", ok, err)
	}
	if _, err := c.IsTradingDay("1990-12-18"); !errors.Is(err, ErrCalendarMissing) {
		t.Fatalf("1990-12-18 should be ErrCalendarMissing, got %v", err)
	}
	if _, err := c.IsTradingDay("2028-01-03"); !errors.Is(err, ErrCalendarMissing) {
		t.Fatalf("2028-01-03 should be ErrCalendarMissing, got %v", err)
	}
	if _, err := c.NextTradingDay("2027-12-31"); !errors.Is(err, ErrCalendarMissing) {
		t.Fatalf("next after 2027-12-31 should be ErrCalendarMissing, got %v", err)
	}
	if _, err := c.NextTradingDay("2027-02-30"); err == nil {
		t.Fatalf("expected invalid date error")
	}
}

func TestBuiltinMetadataMatchesCSV(t *testing.T) {
	meta := BuiltinMetadata()
	if meta.ID != "builtin-1990-2027" || meta.Version != "v1" {
		t.Fatalf("unexpected metadata: %+v", meta)
	}
	if meta.TradingDayCount != 9040 {
		t.Fatalf("trading_day_count=%d want 9040", meta.TradingDayCount)
	}
	if meta.CoverageStart != "1990-12-19" || meta.CoverageEnd != "2027-12-31" {
		t.Fatalf("coverage=[%s,%s]", meta.CoverageStart, meta.CoverageEnd)
	}
	sum := sha256.Sum256(tradingDaysCSV)
	if got := hex.EncodeToString(sum[:]); got != meta.CSVSHA256 {
		t.Fatalf("csv sha256=%s metadata=%s", got, meta.CSVSHA256)
	}
	if got := builtinCalendar.ID; got != meta.ID {
		t.Fatalf("calendar id=%s meta id=%s", got, meta.ID)
	}
}

func TestEmbeddedValidationRejectsBadMetadata(t *testing.T) {
	if _, _, err := parseEmbedded(tradingDaysCSV, []byte(`{"id":"x"}`)); err == nil {
		t.Fatal("expected validation error for incomplete metadata")
	}
	if _, _, err := parseEmbedded(tradingDaysCSV, metadataJSONWithBadCount(t)); err == nil {
		t.Fatal("expected validation error for bad count")
	}
}

func metadataJSONWithBadCount(t *testing.T) []byte {
	t.Helper()
	return []byte(`{"id":"builtin-1990-2027","version":"v1","source":"calendar.json","coverage_start":"1990-12-19","coverage_end":"2027-12-31","trading_day_count":1,"csv_sha256":"5592b553198a756090b2c8a7cbec118d201906e99b29a2f8ffb2b8a67916a3b4","generated_from":"test"}`)
}

func TestFileCalendarExtraOpen(t *testing.T) {
	spec := Calendar{
		ID:        "test",
		Start:     "2026-12-25",
		End:       "2026-12-29",
		Holidays:  []string{"2026-12-28"},
		ExtraOpen: []string{"2026-12-27"}, // Sunday open override
	}
	c, err := New(spec)
	if err != nil {
		t.Fatal(err)
	}
	got, err := c.NextTradingDay("2026-12-25")
	if err != nil {
		t.Fatal(err)
	}
	if got != "2026-12-27" {
		t.Fatalf("got %s want 2026-12-27", got)
	}
	got, err = c.NextTradingDay("2026-12-27")
	if err != nil {
		t.Fatal(err)
	}
	if got != "2026-12-29" {
		t.Fatalf("got %s want 2026-12-29", got)
	}
}
