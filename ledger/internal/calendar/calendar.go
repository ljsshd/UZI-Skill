package calendar

import (
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"time"
)

const DateLayout = "2006-01-02"

// ErrCalendarMissing means the calendar has no rule/data for the requested date.
// We deliberately return an error instead of silently assuming a weekday is open.
var ErrCalendarMissing = errors.New("trading calendar missing date")

// Metadata describes the embedded built-in trading calendar. It matches
// internal/calendar/data/metadata.json and is exposed for dashboard/docs.
type Metadata struct {
	ID              string `json:"id"`
	Version         string `json:"version"`
	Source          string `json:"source"`
	CoverageStart   string `json:"coverage_start"`
	CoverageEnd     string `json:"coverage_end"`
	TradingDayCount int    `json:"trading_day_count"`
	CSVSHA256       string `json:"csv_sha256"`
	GeneratedFrom   string `json:"generated_from"`
}

// Calendar is the trading calendar used for expected_exit_date calculations.
// For file/spec calendars weekends are closed by default, holidays are closed,
// and extra_open can override. The built-in calendar is an explicit day set.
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
	days    map[string]bool // non-nil for embedded built-in calendar
}

//go:embed data/trading_days.csv
var tradingDaysCSV []byte

//go:embed data/metadata.json
var metadataJSON []byte

var (
	builtinMeta     Metadata
	builtinCalendar *Calendar
)

func init() {
	meta, days, err := parseEmbedded(tradingDaysCSV, metadataJSON)
	if err != nil {
		panic(fmt.Sprintf("embedded calendar validation failed: %v", err))
	}
	start, err := ParseDate(meta.CoverageStart)
	if err != nil {
		panic(fmt.Sprintf("embedded calendar coverage_start invalid: %v", err))
	}
	end, err := ParseDate(meta.CoverageEnd)
	if err != nil {
		panic(fmt.Sprintf("embedded calendar coverage_end invalid: %v", err))
	}
	builtinMeta = meta
	builtinCalendar = &Calendar{
		ID:      meta.ID,
		Start:   meta.CoverageStart,
		End:     meta.CoverageEnd,
		start:   start,
		end:     end,
		days:    days,
		holiday: map[string]bool{},
		extra:   map[string]bool{},
	}
}

// parseEmbedded validates the embedded CSV + metadata consistency: sha256 of
// the CSV bytes, trading day count, coverage start/end, format, ordering and
// uniqueness. Any mismatch is a programming/packaging error and panics.
func parseEmbedded(csvBytes, metaBytes []byte) (Metadata, map[string]bool, error) {
	var meta Metadata
	if err := json.Unmarshal(metaBytes, &meta); err != nil {
		return meta, nil, fmt.Errorf("parse metadata.json: %w", err)
	}
	if meta.ID == "" || meta.Version == "" || meta.CoverageStart == "" || meta.CoverageEnd == "" {
		return meta, nil, fmt.Errorf("metadata missing required fields")
	}
	sum := sha256.Sum256(csvBytes)
	if got := hex.EncodeToString(sum[:]); got != meta.CSVSHA256 {
		return meta, nil, fmt.Errorf("csv_sha256 mismatch: metadata=%s actual=%s", meta.CSVSHA256, got)
	}
	lines := strings.Split(strings.TrimSuffix(string(csvBytes), "\n"), "\n")
	if len(lines) != meta.TradingDayCount {
		return meta, nil, fmt.Errorf("trading_day_count mismatch: metadata=%d csv=%d", meta.TradingDayCount, len(lines))
	}
	if len(lines) == 0 {
		return meta, nil, fmt.Errorf("embedded trading days empty")
	}
	if lines[0] != meta.CoverageStart || lines[len(lines)-1] != meta.CoverageEnd {
		return meta, nil, fmt.Errorf("coverage mismatch: metadata=[%s,%s] csv=[%s,%s]",
			meta.CoverageStart, meta.CoverageEnd, lines[0], lines[len(lines)-1])
	}
	days := make(map[string]bool, len(lines))
	prev := ""
	for i, line := range lines {
		if _, err := ParseDate(line); err != nil {
			return meta, nil, fmt.Errorf("csv line %d: %w", i+1, err)
		}
		if days[line] {
			return meta, nil, fmt.Errorf("csv line %d: duplicate date %s", i+1, line)
		}
		if prev != "" && line <= prev {
			return meta, nil, fmt.Errorf("csv line %d: not strictly increasing %s <= %s", i+1, line, prev)
		}
		days[line] = true
		prev = line
	}
	return meta, days, nil
}

// BuiltinMetadata returns a copy of the embedded built-in calendar metadata.
func BuiltinMetadata() Metadata { return builtinMeta }

// Builtin returns the built-in calendar from embedded trading day data
// covering 1990-12-19 through 2027-12-31.
func Builtin() *Calendar { return builtinCalendar }

// New validates and compiles a calendar specification (holidays/extra_open).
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
		ID:        spec.ID,
		Start:     spec.Start,
		End:       spec.End,
		Holidays:  append([]string(nil), spec.Holidays...),
		ExtraOpen: append([]string(nil), spec.ExtraOpen...),
		start:     start,
		end:       end,
		holiday:   make(map[string]bool),
		extra:     make(map[string]bool),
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
	if c.days != nil {
		return c.days[date], nil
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
		if c.days != nil {
			if c.days[formatDate(next)] {
				return formatDate(next), nil
			}
			continue
		}
		if c.isTradingDayTime(next) {
			return formatDate(next), nil
		}
	}
	return "", fmt.Errorf("%w: no trading day found after %s", ErrCalendarMissing, date)
}
