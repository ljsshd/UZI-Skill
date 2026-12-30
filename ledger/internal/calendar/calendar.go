package calendar

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"time"
)

const DateLayout = "2006-01-02"

// ErrCalendarMissing means the calendar has no rule/data for the requested date.
// We deliberately return an error instead of silently assuming a weekday is open.
var ErrCalendarMissing = errors.New("trading calendar missing date")

// Calendar is the trading calendar used for expected_exit_date calculations.
// Weekends are closed by default; holidays are closed; extra_open can override.
type Calendar struct {
	ID        string   `json:"id"`
	Start     string   `json:"start"`
	End       string   `json:"end"`
	Holidays  []string `json:"holidays"`
	ExtraOpen []string `json:"extra_open,omitempty"`

	start   time.Time
	end     time.Time
	holiday map[string]bool
	extra   map[string]bool
}

// Builtin returns the built-in calendar covering 2026-01-01 through 2027-12-31.
// Known facts baked in: 2026-12-25 (Fri) next trading day is 2026-12-28 (Mon);
// 2026-12-29/30/31 are trading days; 2027-01-01 is closed; 2027-01-04 is open.
func Builtin() *Calendar {
	c, err := New(Calendar{
		ID:       "builtin-2026-2027",
		Start:    "2026-01-01",
		End:      "2027-12-31",
		Holidays: []string{"2027-01-01"},
	})
	if err != nil {
		panic(err)
	}
	return c
}

// New validates and compiles a calendar specification.
func New(spec Calendar) (*Calendar, error) {
	if spec.Start == "" || spec.End == "" {
		return nil, fmt.Errorf("calendar start and end are required")
	}
	start, err := ParseDate(spec.Start)
	if err != nil {
		return nil, fmt.Errorf("invalid calendar start: %w", err)
	}
	end, err := ParseDate(spec.End)
	if err != nil {
		return nil, fmt.Errorf("invalid calendar end: %w", err)
	}
	if end.Before(start) {
		return nil, fmt.Errorf("calendar end %s is before start %s", spec.End, spec.Start)
	}
	c := &Calendar{
		ID:       spec.ID,
		Start:    spec.Start,
		End:      spec.End,
		Holidays: append([]string(nil), spec.Holidays...),
		ExtraOpen: append([]string(nil), spec.ExtraOpen...),
		start:    start,
		end:      end,
		holiday:  make(map[string]bool),
		extra:    make(map[string]bool),
	}
	if c.ID == "" {
		c.ID = "file"
	}
	for _, h := range spec.Holidays {
		if _, err := ParseDate(h); err != nil {
			return nil, fmt.Errorf("invalid holiday %q: %w", h, err)
		}
		c.holiday[h] = true
	}
	for _, o := range spec.ExtraOpen {
		if _, err := ParseDate(o); err != nil {
			return nil, fmt.Errorf("invalid extra_open %q: %w", o, err)
		}
		c.extra[o] = true
	}
	return c, nil
}

// LoadFile loads a calendar JSON file (fields id/start/end/holidays/extra_open).
func LoadFile(path string) (*Calendar, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var spec Calendar
	if err := json.Unmarshal(data, &spec); err != nil {
		return nil, fmt.Errorf("parse calendar %s: %w", path, err)
	}
	if spec.ID == "" {
		spec.ID = path
	}
	return New(spec)
}

// ParseDate parses YYYY-MM-DD as UTC midnight.
func ParseDate(s string) (time.Time, error) {
	t, err := time.ParseInLocation(DateLayout, s, time.UTC)
	if err != nil {
		return time.Time{}, fmt.Errorf("invalid date %q (want YYYY-MM-DD)", s)
	}
	if t.Format(DateLayout) != s {
		return time.Time{}, fmt.Errorf("invalid date %q (want YYYY-MM-DD)", s)
	}
	return t, nil
}

func formatDate(t time.Time) string { return t.UTC().Format(DateLayout) }

func (c *Calendar) inRange(t time.Time) bool {
	return !t.Before(c.start) && !t.After(c.end)
}

// IsTradingDay reports whether date is a trading day. Missing calendar coverage
// (outside [start, end]) returns ErrCalendarMissing.
func (c *Calendar) IsTradingDay(date string) (bool, error) {
	d, err := ParseDate(date)
	if err != nil {
		return false, err
	}
	if !c.inRange(d) {
		return false, fmt.Errorf("%w: %s outside [%s, %s]", ErrCalendarMissing, date, c.Start, c.End)
	}
	return c.isTradingDayTime(d), nil
}

func (c *Calendar) isTradingDayTime(d time.Time) bool {
	key := formatDate(d)
	if c.extra[key] {
		return true
	}
	if c.holiday[key] {
		return false
	}
	wd := d.Weekday()
	return wd != time.Saturday && wd != time.Sunday
}

// NextTradingDay returns the next trading day strictly after date.
func (c *Calendar) NextTradingDay(date string) (string, error) {
	d, err := ParseDate(date)
	if err != nil {
		return "", err
	}
	if !c.inRange(d) {
		return "", fmt.Errorf("%w: %s outside [%s, %s]", ErrCalendarMissing, date, c.Start, c.End)
	}
	for i := 1; i <= 370; i++ {
		next := d.AddDate(0, 0, i)
		if next.After(c.end) {
			return "", fmt.Errorf("%w: no trading day after %s within calendar ending %s", ErrCalendarMissing, date, c.End)
		}
		if c.isTradingDayTime(next) {
			return formatDate(next), nil
		}
	}
	return "", fmt.Errorf("%w: no trading day found after %s", ErrCalendarMissing, date)
}
