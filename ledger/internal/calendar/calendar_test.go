package calendar

import (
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
}

func TestCalendarMissingReturnsError(t *testing.T) {
	c := Builtin()
	if _, err := c.NextTradingDay("2025-12-31"); !errors.Is(err, ErrCalendarMissing) {
		t.Fatalf("expected ErrCalendarMissing before start, got %v", err)
	}
	if _, err := c.NextTradingDay("2027-12-31"); !errors.Is(err, ErrCalendarMissing) {
		t.Fatalf("expected ErrCalendarMissing after end, got %v", err)
	}
	if _, err := c.NextTradingDay("2027-02-30"); err == nil {
		t.Fatalf("expected invalid date error")
	}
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
